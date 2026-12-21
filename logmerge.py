#!/usr/bin/python3
# QSD5.340 (test 677 QX-078 step 2): the cluster log (/TopStordata/TopStorglobal.log, read by info/logs and #/logs on the node that
# holds the cluster address) was only the file of the node that leads; a leader change lost every row the old leader had.
# Every row is also kept in etcd as log/<host>_<stamp> (logmsg.py) and copied to the members (checksyncs.py -> synclogs.sh, which
# now also appends the row to the member's file).  This tool closes the gaps:
#   logmerge.py merge <etcd ip to read> [<etcd ip to copy missing keys to>]
#        rows of log/ that the local file lacks are added (one row per date+time+host+type+user+code, the same key
#        logmsg2.sh uses), and the file is put back in date+time order (oldest first).  Run by a node that comes back or joins
#        (checksyncs.py restetcd, from the leader's etcd) and, in the background, by a node that has just taken over
#        (leaderlost.sh, from its own etcd).  Never part of the take over itself.
#   logmerge.py prune <etcd ip> [days]
#        log/ keys and sync/log requests older than <days> (default 7) are deleted (one range delete per host).
#   logmerge.py lines <value>...   (test aid) prints the file line each log/ value stands for.
# Only one merge runs at a time; writers of the file share the lock with logmsg2.sh (flock on LOCKFILE).
import sys, os, json, re, fcntl, time
from datetime import datetime

GLOG = os.environ.get('TOPSTOR_GLOG', '/TopStordata/TopStorglobal.log')
LOCKFILE = os.environ.get('TOPSTOR_GLOG_LOCK', '/TopStordata/.TopStorglobal.lock')
MERGELOCK = os.environ.get('TOPSTOR_GLOG_MERGELOCK', '/TopStordata/.TopStorglobal.merge')
KEEPDAYS = 7
IPRE = re.compile(r'^[0-9]{1,3}(\.[0-9]{1,3}){3}$')

def _etcd(ip, path, q, timeout=10):
 import http.client
 conn = http.client.HTTPConnection(ip, 2379, timeout=timeout)
 try:
  conn.request('POST', path, json.dumps(q))
  res = conn.getresponse()
  body = json.loads(res.read().decode())
  if res.status != 200 or 'header' not in body:
   raise ValueError('etcd '+ip+' '+path+' answered '+str(res.status))
  return body
 finally:
  conn.close()

def _b64(s):
 from base64 import b64encode
 return b64encode(s.encode() if isinstance(s, str) else s).decode()

def _prefixend(p):
 b = p.encode()
 return b[:-1]+bytes([b[-1]+1])

def getprefix(ip, prefix):
 from base64 import b64decode
 body = _etcd(ip, '/v3/kv/range', {'key': _b64(prefix), 'range_end': _b64(_prefixend(prefix))}, timeout=30)
 if body.get('more'):
  raise ValueError('paged answer')
 return [(b64decode(e['key']).decode('utf-8', 'replace'), b64decode(e.get('value', '')).decode('utf-8', 'replace'))
         for e in body.get('kvs', [])]

def putkey(ip, key, val):
 _etcd(ip, '/v3/kv/put', {'key': _b64(key), 'value': _b64(val)})

def delrange(ip, key, end):
 body = _etcd(ip, '/v3/kv/deleterange', {'key': _b64(key), 'range_end': _b64(end)}, timeout=30)
 return int(body.get('deleted', 0))

def rowof(value, stamp=''):
 # the file line logmsg2.sh writes for a log/ value ('/TopStor/logmsg2.sh dt tm host code type user arg...'), or None for a
 # value logmsg2.sh would turn into a LogError line
 parts = value.split()
 if not parts or not parts[0].endswith('logmsg2.sh'):
  return None
 args = parts[1:]
 if len(args) < 7:
  return None
 dt, tm, host, msg, typ, user = args[:6]
 code = msg+'@@'+''.join('@'+v for v in args[6:])
 key = ' '.join([dt, tm, host, typ, user, code])
 dtn = stamp[:-6] if (stamp.isdigit() and len(stamp) > 6) else str(int(time.time()))
 return key, key+' '+dtn

def keyof(line):
 return ' '.join(line.split()[:6])

def _when(line):
 f = line.split()
 if len(f) < 2:
  return None
 try:
  return datetime.strptime(f[0]+' '+f[1], '%m/%d/%Y %H:%M:%S')
 except ValueError:
  return None

def ordered(lines):
 # oldest first by date and time; a line without a date keeps its place after the line before it (stable sort)
 last = datetime.min
 keyed = []
 for i, line in enumerate(lines):
  w = _when(line)
  if w is None:
   w = last
  last = w
  keyed.append((w, i, line))
 keyed.sort()
 return [x[2] for x in keyed]

def mergelines(filelines, values):
 # values: [(logid, value)]; returns (new file lines or None when nothing is missing, rows added)
 have = set(keyof(l) for l in filelines)
 add = []
 for logid, value in values:
  r = rowof(value, logid.rsplit('_', 1)[-1])
  if r is None or r[0] in have:
   continue
  have.add(r[0])
  add.append(r[1])
 if not add:
  return None, 0
 return ordered(filelines+add), len(add)

def _lock(path, block=True, wait=20):
 fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
 end = time.time()+wait
 while True:
  try:
   fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
   return fd
  except OSError:
   if not block or time.time() > end:
    os.close(fd)
    return None
   time.sleep(0.1)

def merge(readip, copyto=''):
 mfd = _lock(MERGELOCK, block=False)
 if mfd is None:
  print('another merge runs')
  return 0
 try:
  logs = [(k[4:], v) for k, v in getprefix(readip, 'log/')]
  fd = _lock(LOCKFILE)
  if fd is None:
   print('the log file stays locked, no merge')
   return 1
  try:
   with open(GLOG, 'a+') as f:
    f.seek(0)
    lines = f.read().split('\n')
    if lines and lines[-1] == '':
     lines = lines[:-1]
    new, n = mergelines(lines, logs)
    if new is not None:
     # written in place (same file, same inode): the API container mounts /TopStordata and readers keep their handle
     f.seek(0)
     f.truncate()
     f.write('\n'.join(new)+'\n')
     f.flush()
     os.fsync(f.fileno())
  finally:
   os.close(fd)
  print('merged', n, 'rows from', readip, 'into', GLOG)
  copied = 0
  if copyto and copyto != readip and IPRE.match(copyto):
   mine = set(k for k, v in getprefix(copyto, 'log/'))
   for logid, value in logs:
    if 'log/'+logid not in mine:
     putkey(copyto, 'log/'+logid, value)
     copied += 1
   print('copied', copied, 'log keys to', copyto)
  return 0
 finally:
  os.close(mfd)

def prune(ip, days=KEEPDAYS):
 cutoff = str(int((time.time()-float(days)*86400)*1000000)).zfill(16)
 hosts = set()
 for k, v in getprefix(ip, 'log/'):
  hosts.add(k[4:].rsplit('_', 1)[0])
 for k, v in getprefix(ip, 'sync/log/'):
  if '/initial' not in k:
   hosts.add(k.split('/')[2].rsplit('_', 1)[0])
 gone = 0
 for h in sorted(hosts):
  if not h or '/' in h:
   continue
  # stamps are %s%f (16 digits): key order is time order, so [<host>_, <host>_<cutoff>) is everything older than the cutoff
  gone += delrange(ip, 'log/'+h+'_', 'log/'+h+'_'+cutoff)
  gone += delrange(ip, 'sync/log/'+h+'_', 'sync/log/'+h+'_'+cutoff)
 print('pruned', gone, 'keys older than', days, 'days on', ip)
 return 0

if __name__ == '__main__':
 if len(sys.argv) >= 3 and sys.argv[1] == 'merge':
  sys.exit(merge(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else ''))
 elif len(sys.argv) >= 3 and sys.argv[1] == 'prune':
  sys.exit(prune(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else KEEPDAYS))
 elif len(sys.argv) >= 3 and sys.argv[1] == 'lines':
  for v in sys.argv[2:]:
   print(rowof(v))
 else:
  print('usage: logmerge.py merge <readip> [copyto ip] | prune <ip> [days] | lines <value>...')
  sys.exit(2)
