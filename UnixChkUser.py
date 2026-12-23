#!/usr/bin/python3
import sys, re
from time import time as timestamp
from secrets import token_hex
from etcdgetpy import etcdget as get
from etcdput import etcdput as put 
from time import time as timestamp
import subprocess

def valid_token(token):
 # a login token as token_hex(16) below makes it: 32 hex characters, nothing else
 return isinstance(token, str) and re.fullmatch('[0-9a-f]{32}', token) is not None

def setlogin(leaderip,myhost, user,passw,token=0):
 # no token: a login, passw is checked and a new token made.  With a token: a renewal, WITHOUT a password check: the caller has
 # found this token in login/<user> or in its own table of sessions.  QSD5.344: any other text is refused (2 characters were
 # enough), an empty password never matches, and neither the password nor the token is written to a file or printed.
 if str(token) != '0' and not valid_token(token):
  return ({},0)
 if str(token) == '0':
  if not passw:
   return ({},0)
  oldpass = str(get(leaderip, 'usershash/'+user)[0])
  if len(oldpass) < 3:
      return({},0)
  cmdline='/TopStor/decthis.sh '+user+' '+oldpass
  pass1=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode().split('_result')[1]
  if passw != pass1 and user=='admin':
   with open('/TopStordata/initstamp','r') as f:
    initstamp = f.read()
   if float(timestamp()) - 330. < float(initstamp):
    oldpass = str(get(leaderip, 'usershashadm/'+user)[0]).replace('\n','')
    cmdline='/TopStor/decthis.sh '+user+' '+oldpass
    pass1=subprocess.run(cmdline.split(),stdout=subprocess.PIPE).stdout.decode().split('_result')[1]
  if passw != pass1:
        return ({},0)
  token = token_hex(16)
 stamp = int(timestamp() + 3600)
 put(leaderip, 'login/'+user,token+'/'+str(stamp))
 userdict = {'user':user, 'timestamp':stamp}
 return (userdict, token)
 

if __name__=='__main__':
 setlogin(*sys.argv[1:])
