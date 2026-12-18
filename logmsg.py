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
 global leaderip, myhost
 z=[]
 knowns=[]
 now=localnow()
 dt=now.strftime("%m/%d/%Y")
 tm=now.strftime("%H:%M:%S")
 z=['/TopStor/logmsg2.sh', dt, tm, myhost ]
 for arg in args:
  z.append(arg)
 knowninfo=get(leaderip, 'known','--prefix')
 for k in knowninfo:
  knowns.append(k[1])
 msg={'req': 'msg2', 'reply':z}
 put(leaderip, 'notification',' '.join(z))
 sendhost(leaderip, str(msg),'recvreply',myhost)
 for k in knowninfo:
  sendhost(k[1], str(msg),'recvreply',myhost)
  knowns.append(k[1])

 stamp=datetime.datetime.now().strftime("%s%f")
 logid=f"{myhost}_{stamp}"

 put(leaderip, f"sync/log/{logid}/request", f"log_{stamp}")
 put(leaderip, f"sync/log/{logid}/request/{myhost}", f"log_{stamp}")
 put(leaderip, f"log/{logid}", " ".join(z))

if __name__=='__main__':
 initlog(getlocal('leaderip')[0], getlocal('clusternode')[0])
 sendlog(*sys.argv[1:])
