"""Verify Firestore notification CRUD and all three ScyllaDB queries via HTTP."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4


class UnexpectedStatus(RuntimeError):
    def __init__(self, method, path, expected, actual, data):
        self.status = actual
        super().__init__(f"{method} {path}: expected HTTP {expected}, got {actual}: {data[:500]!r}")


class API:
    def __init__(self, base_url):
        self.base_url = base_url.rstrip("/")

    def request(self, method, path, *, token=None, body=None, status=200):
        headers = {}
        payload = None
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = Request(self.base_url + path, data=payload, headers=headers, method=method)
        try:
            response = urlopen(request, timeout=25)
        except HTTPError as error:
            response = error
        with response:
            data = response.read()
            if response.code != status:
                raise UnexpectedStatus(method, path, status, response.code, data)
            return json.loads(data)


def event_path(dimension, value, start, end, **options):
    params = {"dimension": dimension, "value": value, "start": start.isoformat(), "end": end.isoformat(), **options}
    return "/admin/events?" + urlencode(params)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def await_events(api, path, token, timeout):
    deadline = monotonic() + timeout
    while True:
        try:
            items = api.request("GET", path, token=token)["items"]
        except UnexpectedStatus as error:
            if error.status != 503 or monotonic() >= deadline:
                raise
        else:
            if len(items) >= 2:
                return items
        check(monotonic() < deadline, "Expected two journal events for the test client")
        sleep(1)


def verify(api, email, password, timeout):
    check(api.request("GET", "/health")["redis"], "Redis health check failed")
    admin = api.request("POST", "/auth/login", body={"email": email, "password": password})["token"]
    start = datetime.now(timezone.utc) - timedelta(seconds=1)
    test_id = uuid4().hex
    client = api.request(
        "POST", "/auth/register", status=201,
        body={"email": f"lab3-{test_id}@example.com", "password": uuid4().hex, "full_name": "Lab 3 smoke test"},
    )
    client_token = client["token"]
    user_id = client["user"]["id"]
    notification = api.request(
        "POST", "/admin/notifications", token=admin,
        body={"user_id": user_id, "subject": f"Lab 3 {test_id}", "body": "ScyllaDB smoke test"},
    )
    note_id = notification["id"]
    note_path = f"/admin/notifications/{note_id}"
    try:
        check(notification["email_status"] == "sent", "SMTP did not accept the test notification")
        check(api.request("GET", note_path, token=admin)["id"] == note_id, "Cannot read created notification")
        change = {"subject": f"Lab 3 updated {test_id}"}
        changed = api.request("PATCH", note_path, token=admin, body=change)
        check(changed["subject"] == change["subject"], "Cannot update notification")
        notes = api.request("GET", "/notifications", token=client_token)
        check(any(n["id"] == note_id and not n["read"] for n in notes), "Unread notification is missing")
        api.request("POST", f"/notifications/{note_id}/read", token=client_token)
        notes = api.request("GET", "/notifications", token=client_token)
        check(any(n["id"] == note_id and n["read"] for n in notes), "Read status was not persisted")

        end = datetime.now(timezone.utc) + timedelta(seconds=1)
        user_path = event_path("user_id", user_id, start, end)
        api.request("GET", user_path, status=401)
        api.request("GET", user_path, token=client_token, status=403)
        api.request("GET", event_path("user_id", user_id, end, start), token=admin, status=422)
        by_user = await_events(api, user_path, admin, timeout)
        check(len(by_user) == 2, "Unexpected events for the test client")
        check([e["operation"] for e in by_user] == ["notification.read", "notification.send"], "Wrong DESC order")
        check(all(e["result"] == "success" and e["resource_id"] == note_id for e in by_user), "Wrong event attribution")
        expected_ids = {e["id"] for e in by_user}
        by_result = api.request("GET", event_path("result", "success", start, end, limit=100), token=admin)["items"]
        check(expected_ids <= {e["id"] for e in by_result}, "Missing events in the result projection")
        for event in by_user:
            by_operation = api.request(
                "GET", event_path("operation", event["operation"], start, end, limit=100), token=admin,
            )["items"]
            check(any(e["id"] == event["id"] for e in by_operation), "Missing event in the operation projection")

        for order, expected in (("desc", by_user), ("asc", by_user[::-1])):
            path = event_path("user_id", user_id, start, end, order=order, limit=1)
            first = api.request("GET", path, token=admin)
            cursor = first["next_cursor"]
            check(first["items"] == expected[:1] and cursor, f"Wrong first page in {order} order")
            second = api.request("GET", path + "&" + urlencode({"cursor": cursor}), token=admin)
            check(second["items"] == expected[1:] and second["next_cursor"] is None, f"Wrong final page in {order} order")
            wrong_query = event_path("result", "success", start, end, order=order, limit=1, cursor=cursor)
            api.request("GET", wrong_query, token=admin, status=422)

        first_event_time = datetime.fromisoformat(by_user[-1]["occurred_at"])
        before = event_path("user_id", user_id, first_event_time - timedelta(seconds=1), first_event_time)
        check(api.request("GET", before, token=admin)["items"] == [], "Period end is not exclusive")
    finally:
        api.request("DELETE", note_path, token=admin)
        api.request("GET", note_path, token=admin, status=404)
    print("PASS: Redis health, Firestore notification CRUD, three ScyllaDB queries, authorization and pagination")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--timeout", type=int, default=30, help="Event delivery timeout in seconds")
    args = parser.parse_args()
    try:
        verify(
            API(args.url), os.getenv("ADMIN_EMAIL", "admin@cinema.local"),
            os.getenv("ADMIN_PASSWORD", "AdminDemo123!"), args.timeout,
        )
    except (RuntimeError, URLError, TimeoutError) as error:
        parser.exit(1, f"FAIL: {error}\n")


if __name__ == "__main__":
    main()
