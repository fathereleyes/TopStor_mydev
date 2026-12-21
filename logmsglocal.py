#!/usr/bin/python3
import subprocess,sys, datetime
import json
from etcdgetpy import etcdget as get
from etcdput import etcdput as put 
from ast import literal_eval as mtuple
from sendhost import sendhost

leaderip = ''
myhsot = ''
def initlog(ldr,host,etcd):
    global leaderip, myhost, etcdip
    leaderip = ldr
    myhost = host
    etcdip = etcd

def sendlog(*args):
 # QSD5.340 (test 677): the same row path as logmsg.py (msg2 to the leader, log/ key and sync/log request for every other node),
 # so a row made here also reaches the members' files and survives a leader change; the known/ copies never arrived.
 import logmsg
 logmsg.initlog(leaderip, myhost)
 logmsg.sendlog(*args)

if __name__=='__main__':
 etcdip = sys.argv[1]
 initlog(get(etcdip, 'leaderip')[0], get(etcdip, 'clusternode')[0])
 sendlog(*sys.argv[2:])
