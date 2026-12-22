"""Fit Amdahl and Universal Scalability Law curves to repeated saturation runs.

The only input is the JSON containing measured runs. No database access occurs.
The generated Typst fragment embeds its SVG, so it is independently portable.
"""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import mean, stdev
import sys

ROOT = Path(__file__).resolve().parents[1]
LOCAL_DEPS = ROOT / ".venv" / "analysis"
if LOCAL_DEPS.is_dir():
    sys.path.insert(0, str(LOCAL_DEPS))

import numpy as np
from scipy.optimize import least_squares


def count(value):
    """Accept an integer or nested counters of failures."""
    if isinstance(value, dict):
        return sum(count(v) for v in value.values())
    return int(value)


def aggregate(runs):
    groups = defaultdict(list)
    for run in runs:
        workers = run["workers"]
        if not isinstance(workers, int) or workers < 1 or workers & (workers - 1):
            raise ValueError(f"Worker count must be a positive power of two: {workers}")
        if not math.isfinite(run["pairs_s"]) or run["pairs_s"] <= 0:
            raise ValueError(f"Invalid pair throughput in run {run}")
        groups[workers].append(run)
    if 1 not in groups or len(groups) < 3:
        raise ValueError("At least three worker counts, including 1, are required")
    points = []
    for workers, samples in sorted(groups.items()):
        rates = [row["pairs_s"] for row in samples]
        point = {
            "workers": workers,
            "runs": len(samples),
            "pairs_s": mean(rates),
            "pairs_sd": stdev(rates) if len(rates) > 1 else None,
            "errors": sum(count(row["errors"]) for row in samples),
            "misses": sum(count(row["misses"]) for row in samples),
        }
        for field in ("write_mean", "read_mean", "write_p95", "read_p95"):
            values = [row[field] for row in samples if row[field] is not None]
            point[field] = mean(values) if values else None
        points.append(point)
    baseline = points[0]["pairs_s"]
    for point in points:
        point["speedup"] = point["pairs_s"] / baseline
        point["efficiency"] = point["speedup"] / point["workers"]
    return points


def usl(workers, alpha, beta=0):
    return workers / (1 + alpha * (workers - 1) + beta * workers * (workers - 1))


def fit_models(points):
    workers = np.array([point["workers"] for point in points], dtype=float)
    observed = np.array([point["speedup"] for point in points])
    baseline = points[0]["pairs_s"]
    models = {}
    for name in ("amdahl", "usl"):
        def residual(parameters):
            return usl(workers, *parameters) - observed

        # Amdahl's serial fraction is bounded by [0, 1]. The contention and
        # coherency terms in USL are constrained to physically meaningful values.
        upper = [1] if name == "amdahl" else [1, np.inf]
        initial = [0.1] if name == "amdahl" else [0.1, 0.001]
        estimate = least_squares(residual, initial, bounds=(0, upper),
                                 ftol=1e-12, xtol=1e-12, gtol=1e-12)
        if not estimate.success:
            raise RuntimeError(f"{name} fitting failed: {estimate.message}")
        alpha = float(estimate.x[0])
        beta = float(estimate.x[1]) if name == "usl" else 0.0
        # The constrained optimizer may represent a boundary zero by a tiny
        # positive number. Treat that numerical noise as zero.
        alpha = 0.0 if alpha < 1e-10 else alpha
        beta = 0.0 if beta < 1e-10 else beta
        predicted = usl(workers, alpha, beta)
        errors = predicted - observed
        sse = float(np.sum(errors ** 2))
        total_variation = float(np.sum((observed - np.mean(observed)) ** 2))
        optimum = max(1.0, math.sqrt((1 - alpha) / beta)) if beta > 0 else None
        models[name] = {
            "alpha": alpha,
            "beta": beta,
            "sse_speedup": sse,
            "rmse_speedup": math.sqrt(sse / len(points)),
            "r2": 1 - sse / total_variation if total_variation > 0 else None,
            "predicted_pairs_s": (predicted * baseline).tolist(),
            "optimum_workers_continuous": optimum,
            "theoretical_peak_pairs_s": float(usl(optimum, alpha, beta) * baseline)
            if optimum is not None else (baseline / alpha if alpha > 0 else None),
        }
    return {
        "baseline_pairs_s": baseline,
        "points": points,
        "models": models,
        "measured_peak": max(points, key=lambda point: point["pairs_s"]),
    }


def format_number(value, decimals=2):
    return "—" if value is None else f"{value:.{decimals}f}".replace(".", ",")


def saturation_svg(result):
    """Generate an SVG with a logarithmic horizontal scale and linear rate axis."""
    points = result["points"]
    models = result["models"]
    baseline = result["baseline_pairs_s"]
    left, top, width, height = 82, 43, 644, 328
    max_workers = points[-1]["workers"]
    smooth = np.geomspace(1, max_workers, 120)
    max_rate = max(
        *(point["pairs_s"] + (point["pairs_sd"] or 0) for point in points),
        *(float(np.max(usl(smooth, model["alpha"], model["beta"]) * baseline))
          for model in models.values()),
    )
    raw_step = max_rate / 5
    scale = 10 ** math.floor(math.log10(raw_step))
    y_step = next(factor * scale for factor in (1, 2, 2.5, 5, 10)
                  if factor * scale >= raw_step)
    y_max = math.ceil(max_rate / y_step) * y_step

    def x(workers):
        return left + width * math.log2(workers) / math.log2(max_workers)

    def y(rate):
        return top + height * (1 - rate / y_max)

    content = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="760" height="465" viewBox="0 0 760 465">',
        '<rect width="760" height="465" fill="white"/>',
        '<g font-family="Arial, DejaVu Sans, sans-serif" font-size="16" fill="#222222">',
        '<text x="82" y="24">Пары записи и чтения в секунду</text>',
    ]
    for step in range(round(y_max / y_step) + 1):
        value = step * y_step
        position = y(value)
        content.append(f'<line x1="{left}" y1="{position:.1f}" x2="{left + width}" y2="{position:.1f}" stroke="#dddddd"/>')
        content.append(f'<text x="{left - 8}" y="{position + 5:.1f}" text-anchor="end">{value:g}</text>')
    for point in points:
        position = x(point["workers"])
        content.append(f'<line x1="{position:.1f}" y1="{top}" x2="{position:.1f}" y2="{top + height}" stroke="#eeeeee"/>')
        content.append(f'<text x="{position:.1f}" y="{top + height + 24}" text-anchor="middle">{point["workers"]}</text>')
    content.append(f'<path d="M {left} {top} V {top + height} H {left + width}" fill="none" stroke="#333333" stroke-width="1.5"/>')
    for name, color, dash in (("amdahl", "#aa4700", "7 5"), ("usl", "#1555a0", "")):
        model = models[name]
        rates = usl(smooth, model["alpha"], model["beta"]) * baseline
        coordinates = " ".join(f"{x(n):.2f},{y(rate):.2f}" for n, rate in zip(smooth, rates))
        content.append(f'<polyline points="{coordinates}" fill="none" stroke="{color}" stroke-width="2.8" stroke-dasharray="{dash}"/>')
    for point in points:
        position = x(point["workers"])
        rate = point["pairs_s"]
        sd = point["pairs_sd"]
        if sd is not None:
            upper, lower = y(rate + sd), y(max(0, rate - sd))
            content.append(f'<path d="M {position:.1f} {upper:.1f} V {lower:.1f} M {position - 5:.1f} {upper:.1f} h 10 M {position - 5:.1f} {lower:.1f} h 10" fill="none" stroke="#222222" stroke-width="1.5"/>')
        content.append(f'<circle cx="{position:.1f}" cy="{y(rate):.1f}" r="5" fill="#222222" stroke="white" stroke-width="1.2"/>')
    content.extend([
        '<text x="404" y="425" text-anchor="middle">Количество потоков (логарифмическая шкала)</text>',
        '<circle cx="92" cy="450" r="5" fill="#222222"/><text x="106" y="455">Замеры</text>',
        '<line x1="227" x2="263" y1="450" y2="450" stroke="#1555a0" stroke-width="2.8"/><text x="272" y="455">USL</text>',
        '<line x1="350" x2="386" y1="450" y2="450" stroke="#aa4700" stroke-width="2.8" stroke-dasharray="7 5"/><text x="395" y="455">Закон Амдала</text>',
        '</g></svg>',
    ])
    return "".join(content)


def typst_fragment(result):
    points = result["points"]
    models = result["models"]
    number = format_number
    lines = [
        "#figure(",
        "  table(",
        "    columns: 8,",
        "    align: center + horizon,",
        "    inset: 3pt,",
        "    table.header([Потоки], [Серии], [Пар/с], [SD], [S(N)], [E(N), %], [Ошибки], [Пропуски]),",
    ]
    for p in points:
        cells = [p["workers"], p["runs"], number(p["pairs_s"]), number(p["pairs_sd"]),
                 number(p["speedup"], 3), number(p["efficiency"] * 100), p["errors"], p["misses"]]
        lines.append("    " + ", ".join(f"[{cell}]" for cell in cells) + ",")
    lines += ["  ),", "  caption: [Пропускная способность, ускорение и эффективность],", ")", "",
              "SD — выборочное стандартное отклонение пропускной способности между сериями. "
              "Ускорение $S(N) = X(N) / X(1)$, эффективность $E(N) = S(N) / N$. "
              "Здесь $X(N)$ — среднее количество успешных пар записи и чтения в секунду для $N$ потоков.", "",
              "#figure(", "  table(", "    columns: 5,", "    align: center + horizon,",
              "    table.header([Потоки], [Запись, сред., мс], [Чтение, сред., мс], [Запись, p95, мс], [Чтение, p95, мс]),"]
    for p in points:
        cells = [p["workers"], *(number(p[key], 3) for key in ("write_mean", "read_mean", "write_p95", "read_p95"))]
        lines.append("    " + ", ".join(f"[{cell}]" for cell in cells) + ",")
    lines += ["  ),", "  caption: [Задержки операций],", ")", "",
              "Задержки усреднены по отдельным сериям с одинаковым числом потоков. "
              "Столбцы p95 содержат среднее 95-х процентилей серий.", "",
              "#figure(", f"  image(bytes({json.dumps(saturation_svg(result), ensure_ascii=False)}), width: 100%),",
              "  caption: [Кривая насыщения. Маркеры — измеренные средние, вертикальные отрезки — ± одно SD],", ")", "",
              "Для модели закона Амдала $S_A(N) = N / (1 + alpha (N - 1))$. "
              "Для универсального закона масштабируемости (USL) "
              "$S_U(N) = N / (1 + alpha (N - 1) + beta N (N - 1))$.",
              "Коэффициент $alpha$ отражает конкуренцию за последовательные ресурсы, "
              "а $beta$ — расходы на взаимодействие между конкурентными исполнителями. "
              "Коэффициенты оценены методом наименьших квадратов по измеренным значениям $S(N)$ "
              "при ограничениях $0 <= alpha <= 1$ и $beta >= 0$. "
              "Модельный throughput вычислен как $X(1) S(N)$.", "",
              "#figure(", "  table(", "    columns: 5,", "    align: center + horizon,",
              "    table.header([Модель], [$alpha$], [$beta$], [RMSE], [$R^2$]),"]
    for model_key, title in (("amdahl", "Амдал"), ("usl", "USL")):
        m = models[model_key]
        cells = [title, number(m["alpha"], 6), number(m["beta"], 6),
                 number(m["rmse_speedup"], 3), number(m["r2"], 3)]
        lines.append("    " + ", ".join(f"[{cell}]" for cell in cells) + ",")
    lines += ["  ),", "  caption: [Оценка параметров моделей и качества приближения],", ")", "",
              "RMSE показывает среднеквадратическую ошибку предсказания безразмерного ускорения. "
              "Коэффициент детерминации $R^2 = 1 - \"SSE\" / \"SST\"$ сравнивает остаточную сумму квадратов "
              "с разбросом наблюдений относительно их среднего.", ""]
    peak = result["measured_peak"]
    lines.append(f"Измеренный максимум составляет {number(peak['pairs_s'])} пар/с при {peak['workers']} потоках.")
    u = models["usl"]
    if u["optimum_workers_continuous"] is not None:
        optimum = u["optimum_workers_continuous"]
        in_range = 1 <= optimum <= points[-1]["workers"]
        lines.append("Математический максимум USL для непрерывного числа потоков определяется из "
                     "$d S_U / d N = 0$ и равен $N_(max) = sqrt((1 - alpha) / beta)$ "
                     "при внутреннем максимуме. "
                     f"Оценка составляет {number(optimum)} потоков и {number(u['theoretical_peak_pairs_s'])} пар/с. "
                     + ("Этот максимум лежит внутри измеренного диапазона." if in_range
                        else "Максимум находится за пределами измеренного диапазона, это экстраполяция модели."))
    else:
        lines.append("Оценка $beta$ равна нулю, модель USL вырождается в модель Амдала без конечного максимума.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "results" / "scale.json")
    parser.add_argument("--output", type=Path, default=ROOT / "results" / "fit.json")
    parser.add_argument("--typst", type=Path, default=ROOT / "results" / "curve.txt")
    args = parser.parse_args()
    raw = json.loads(args.input.read_text(encoding="utf-8-sig"))
    runs = raw if isinstance(raw, list) else raw["runs"]
    result = fit_models(aggregate(runs))
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    args.typst.write_text(typst_fragment(result), encoding="utf-8")
    print(f"Model fit: {args.output}")
    print(f"Typst fragment: {args.typst}")


if __name__ == "__main__":
    main()
