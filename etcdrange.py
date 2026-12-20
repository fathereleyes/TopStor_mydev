#!/usr/bin/python3
# QSD5.338: one etcd read over etcd's own HTTP interface (/v3/kv/range), returned as the bytes 'etcdctl get' prints
# ("key\nvalue\n" per entry, in key order), so the readers that used to start etcdctl parse it unchanged.
# Each etcdctl start costs about 35 ms of CPU; the web API's hosts/allinfo alone made about 30 of them per call (2 s idle,
# 7.6 s under a client write on a 2-vCPU leader), and the Service Performance page asks for it every 5 s.
# On any doubt (no answer, error, a paged answer, a filter instead of a prefix) it returns None and the caller starts
# etcdctl as before; after a failed HTTP read this process uses etcdctl for that address for 60 s.
# Same reader as pace/etcdgetpy.py (QSD5.337). pace/etcdget.py (heartbeat's failover watch) is not touched.
import json
from time import monotonic

_nohttp = {}

class Out:
 def __init__(self, out):
  self.stdout = out
  self.returncode = 0

def etcdrange(etcd, key, prefix=''):
 if _nohttp.get(etcd, 0) > monotonic() or prefix not in ('', '--prefix') or not isinstance(key, str) or key == '':
  return None
 import http.client
 from base64 import b64encode, b64decode
 conn = None
 try:
  k = key.encode()
  q = {'key': b64encode(k).decode()}
  if prefix:
   if k[-1] == 255:
    return None
   q['range_end'] = b64encode(k[:-1]+bytes([k[-1]+1])).decode()
  conn = http.client.HTTPConnection(etcd, 2379, timeout=0.5)
  conn.connect()
  conn.sock.settimeout(3)
  conn.request('POST', '/v3/kv/range', json.dumps(q))
  res = conn.getresponse()
  body = json.loads(res.read().decode())
  if res.status != 200 or 'header' not in body or body.get('more'):
   raise ValueError('no range answer')
  return Out(b''.join(b64decode(e['key'])+b'\n'+b64decode(e.get('value', ''))+b'\n' for e in body.get('kvs', [])))
 except Exception:
  _nohttp[etcd] = monotonic()+60
  return None
 finally:
  if conn is not None:
   conn.close()
