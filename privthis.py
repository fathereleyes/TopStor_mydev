#!/usr/bin/python3
import subprocess,sys, datetime
from logqueue import queuethis
import json
from etcdgetpy import etcdget as get
from ast import literal_eval as mtuple
from socket import gethostname as hostname
from sendhost import sendhost
def privthis(*bargs):
 etcd = bargs[0]
 priv = bargs[1] 
 userreq = bargs[2]
 if userreq in ['admin','system']:
  return 'true' 
 # QSD5.344: the exact flag '<priv>-true' among the flag fields (<uid>:<gid>:/<pool>/<user>/<size>/<flags...>), as in
 # fapi.has_privilege: the text was searched in the whole record, so a user NAMED like a flag had it
 userpriv = str((get(etcd, 'usersinfo/'+userreq) or [''])[0])
 return 'true' if priv and priv+'-true' in userpriv.split('/')[4:] else 'False'

if __name__=='__main__':
 privthis(*sys.argv[1:])
