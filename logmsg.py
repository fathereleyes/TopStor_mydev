#!/usr/bin/python3
import subprocess,sys, datetime
import json
from etcdgetlocalpy import etcdget as getlocal
from etcdgetpy import etcdget as get
from etcdput import etcdput as put 
from ast import literal_eval as mtuple
from sendhost import sendhost

leaderip = ''
myhsot = ''
def initlog(ldr,host):
    global leaderip, myhost
    leaderip = ldr
    myhost = host

def localnow():
 # QSD5.334 (test 672 step 1): the node's time zone can change while this process runs (Running Nodes, Time Zone):
 # a running python keeps the zone it started with, and the flask container (the API) bind-mounts the old
 # /etc/localtime. HostManualconfigTZ writes the zone now in force to /TopStordata/timezone; use it when it is there.
 try:
  with open('/TopStordata/timezone') as f:
   name = f.read().strip()
  if name:
   from zoneinfo import ZoneInfo
   return datetime.datetime.now(ZoneInfo(name))
 except Exception:
  pass
 return datetime.datetime.now()

def sendlog(*args):
 # QSD5.340 (test 677 QX-078 step 2): the cluster log must survive a leader change, so every node keeps every row in its own
 # /TopStordata/TopStorglobal.log.  The leader gets the row by msg2 (as before); every other node, the originating member
 # included, gets it from the log/ key through the sync/log request (checksyncs.py -> synclogs.sh -> logmsg2.sh).  So the
 # LEADER is marked as done, not the originator: the originator marked itself and never wrote its own row (it only reached
 # the leader's file).  The msg2 copies to the known/ nodes are gone: known/ is empty once a node was lost (heartbeat.py
 # deletes it, only a fresh join adds it), so they never arrived, and the sync path is now the one way to the members.
 # A failed send (rabbit down, sendhost.py has no try) no longer stops the row: the log/ key and the request are written
 # first, and the leader is then not marked, so it takes the row through the sync path as well.
 global leaderip, myhost
 z=[]
 now=localnow()
 dt=now.strftime("%m/%d/%Y")
 tm=now.strftime("%H:%M:%S")
 z=['/TopStor/logmsg2.sh', dt, tm, myhost ]
 for arg in args:
  z.append(arg)
 msg={'req': 'msg2', 'reply':z}
 stamp=datetime.datetime.now().strftime("%s%f")
 logid=f"{myhost}_{stamp}"
 leader = myhost
 try:
  ldr = str(get(leaderip, 'leader')[0]).strip()
  if ldr and ldr not in ('_1', '-1', 'None') and ' ' not in ldr:
   leader = ldr
 except Exception:
  pass
 put(leaderip, f"log/{logid}", " ".join(z))
 put(leaderip, 'notification',' '.join(z))
 sent = 1
 try:
  sendhost(leaderip, str(msg),'recvreply',myhost)
 except Exception:
  sent = 0
 put(leaderip, f"sync/log/{logid}/request", f"log_{stamp}")
 if sent:
  put(leaderip, f"sync/log/{logid}/request/{leader}", f"log_{stamp}")

if __name__=='__main__':
 initlog(getlocal('leaderip')[0], getlocal('clusternode')[0])
 sendlog(*sys.argv[1:])
