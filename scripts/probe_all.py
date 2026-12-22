"""Probe CL ALL explicitly on a single partition independent of the batch log."""
import json
from uuid import uuid4
from cassandra import ConsistencyLevel as CL, Unavailable
from cassandra.cluster import Cluster
from cassandra.query import SimpleStatement
from cassandra.policies import FallthroughRetryPolicy
c=Cluster(['scylla1','scylla2'],protocol_version=4)
try:
    s=c.connect('cinema_lab_experiment')
    rf=s.execute("SELECT replication FROM system_schema.keyspaces WHERE keyspace_name='cinema_lab_experiment'").one().replication
    assert rf['datacenter1']=='3'
    result={'rf':dict(rf)}
    k=uuid4()
    for name,query in [
        ('write',"INSERT INTO events_by_result (result,bucket,occurred_at,id,operation,user_id,resource_id) VALUES ('control','2026-12-19',0,%s,'probe','0','0')"),
        ('read',"SELECT id FROM events_by_result WHERE result='control' AND bucket='2026-12-19' AND occurred_at=0 AND id=%s")]:
        try:
            rows=s.execute(SimpleStatement(query,consistency_level=CL.ALL,retry_policy=FallthroughRetryPolicy()),(k,))
            if name=='read':
                assert rows.one().id==k
            result[name]='ok'
        except Unavailable as e:
            result[name]=dict(error='Unavailable',required=e.required_replicas,alive=e.alive_replicas)
    print(json.dumps(result))
finally:
    c.shutdown()
