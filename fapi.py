#!/usr/bin/python3
import time as _startclock; _FAPI_T0 = _startclock.time()      # for the start-up log at the bottom: when the interpreter started
import time
# sample-data mode (pzfs UI work): /TopStordata/mockapi exists -> serve mockfapi.py instead of the real API (rm it to switch off)
import os as _os
if _os.path.exists('/TopStordata/mockapi'):
    import mockfapi; mockfapi.run(); raise SystemExit
import flask, os, Evacuate, subprocess, Joincluster, sys, re
from getversions import getversions
from functools import wraps
from copy import deepcopy
from flask import request, jsonify, render_template, redirect, url_for, g, send_file
import re, ipaddress, traceback
import Hostsconfig
from Hostconfig import config, ntp_refusal
from allphysicalinfo import getall, initallphy
from uservalid import check_new_user_coded, check_password, logname
from UnixChkUser import setlogin, valid_token
import sqlite3
from etcdget2 import etcdgetjson
from etcdgetlocalpy import etcdget  as get
from etcddellocal import etcddel  as dels 
from etcdput import etcdput as put
from sendhost import sendhost
from socket import gethostname as hostname
from getlogs import getlogs, onedaylog
from fapistats import allvolstats, cpuperf
from datetime import datetime
from getallraids import newraids
from fastselect import selectdisks
from raid10 import selectraid10
from raid5060 import selectraid50, selectraid60, raidwidthof
from secrets import token_hex
from time import time as timestamp
import logmsg, refusedlog
from collectNodeConfig import getConfig, downloadConfig
import zipfile, io
from time import sleep
import socket
import json
import threading

_cmdctx = threading.local()
_orig_popen_init = subprocess.Popen.__init__

def _cmdaudit_popen_init(self, args, *a, **kw):
 try:
  cmds = getattr(_cmdctx, 'commands', None)
  if cmds is not None:
   cmds.append(args if isinstance(args, str) else ' '.join(str(x) for x in args))
 except:
  pass
 return _orig_popen_init(self, args, *a, **kw)

subprocess.Popen.__init__ = _cmdaudit_popen_init

getalltimestamp = 0
os.environ['ETCDCTL_API'] = '3'
loggedusers = dict() 
alldsks = []
allpools = 0
allgroups = []
allvolumes = []
allusers = []
readyhosts = []
activehosts = []
losthosts = []
possiblehosts = []
pooldict = dict()
app = flask.Flask(__name__)
app.config["DEBUG"] = True
import logging as _logging
class _MaskSecretsFilter(_logging.Filter):
 # QSD5.323 (test 653): the request log line holds the whole query string; CHAP secrets, passwords and tokens are masked
 def filter(self, record):
  try:
   record.msg = mask_secrets(record.getMessage())
   record.args = ()
  except Exception:
   pass
  return True
_logging.getLogger('werkzeug').addFilter(_MaskSecretsFilter())
logcatalog = ''
with open('/TopStor/msgsglobal.txt') as f:
 logcatalog = f.read().split('\n')
logdict = dict()
for log in logcatalog:
 msgcode= log.split(':')[0]
 logdict[msgcode] = log.replace(msgcode+':','').split(' ')
allinfo = 0

def is_valid_ip(ip):
    try:
        ipaddress.ip_address(ip)
        return 10 if '%' in str(ip) else 0      # QSD5.344: any text may follow the % of an IPv6 address
    except ValueError:
        return 10 


def is_unique_ip(ip, vtype='NZ#@A' ):
        global leaderip
        if not ip or not str(ip).strip():
            return 0
        allvols = get('vol', '--prefix')
        allvols = [x for x in allvols if vtype not in str(x)]
        allvols = str(allvols)
        allnodes= get('Active','--prefix')
        allnodes = str(allnodes)
        allpartners= get('Partner','--prefix')
        allpartners = str(allpartners)
        allips = allvols+'/'+leaderip+'/'+allnodes+'/'+allpartners
        ip_pattern = rf'\b{re.escape(ip)}\b' 
        if bool(re.search(ip_pattern,allips)):
                    print("Invalid IP")
                    return 100 
        print("Valid IP")
        return 0

# Every user is a member of the group Everyone, always: the front end neither shows nor edits it, so the group lists
# it sends never contain it.  Every command that sets the groups of a user goes through this function.
EVERYONE = 'Everyone'
def with_everyone(groupstr):
        names = [g for g in str(groupstr).split(',') if g and g != 'NoGroup']
        if EVERYONE not in names:
                names.append(EVERYONE)
        return ','.join(names)

# Everyone as the group of a share means all users (every user is a member of it): when it is among the groups the
# others add nothing, so the share gets Everyone alone.
def only_everyone(groups):
        names = [g for g in str(groups).split(',') if g]
        return EVERYONE if EVERYONE in names else groups

# Which volumes may share the IP address a new or changed volume asks for.  is_unique_ip() leaves out the volumes whose etcd
# key holds this text: a CIFS share may share an address only with the CIFS shares of the same context (the workgroup shares
# volumes/CIFS/..., the shares of a domain volumes/CIFS_<domain>/...: one share container serves one workgroup or one domain),
# homes with homes, iSCSI with iSCSI; NFS shares share no address at all.
def ip_context(kind, domain=''):
        if kind == 'CIFS':
                return 'volumes/CIFS/'
        if kind == 'CIFSdom':
                return 'volumes/CIFS_'+str(domain)+'/'
        if kind.startswith('CIFS_'):
                return 'volumes/'+kind+'/'
        if 'NFS' in kind:
                return 'ANYthing'
        return kind

def has_privilege(priv, user):
        # same rule as /TopStor/privthis.sh: admin and system may do everything, any other user needs the privilege flag '<priv>-true' in
        # usersinfo/<user>.  Read from etcd here: this code runs inside the 'flask' container, where privthis.sh cannot work (/bin/sh is dash
        # and there is no docker CLI), so shelling out answered 'false' for every non-admin user, also for one that HAS the privilege.
        if user in ('admin', 'system'):
                return True
        try:
                info = str(get('usersinfo/'+str(user))[0])
                # QSD5.344: only the flag fields count (<uid>:<gid>:/<pool>/<user>/<size>/<flags...>): a user NAMED '<priv>-true' has nothing
                return str(priv)+'-true' in info.split('/')[4:]
        except Exception:
                return False

def no_privilege(priv, data):
        # QSD5.344: None when the caller has the privilege, else the refusal (logged): asked before anything is written or queued
        if has_privilege(priv, data['response']):
                return None
        logmsg.sendlog('Priv1004','error','system',data['response'])
        return {'response': data['response'], 'error': 'noprivilege'}

UPLOAD_DIR = '/TopStordata/uploads'
def save_upload(upload):
        # QSD5.344: saves an uploaded file and returns its path, None when it cannot be saved.  The caller's file name was joined to
        # /TopStordata as it was: '/TopStor/x' or '../TopStor/x' replaced a product script, 'smb.conf' a file the node uses.  Only the
        # base name counts, in letters, digits and . _ - (the path is one word of a command line), in a folder of its own (the same as in
        # the maintainer's qcv-merged-20261123); a symbolic link is not followed
        name = os.path.basename(str(upload.filename).replace('\\', '/')).replace(' ', '')
        name = re.sub(r'[^A-Za-z0-9._-]', '_', name)[-100:].lstrip('.-')
        if not name:
                return None
        path = UPLOAD_DIR+'/'+name
        try:
                os.makedirs(UPLOAD_DIR, mode=0o700, exist_ok=True)
                if os.path.islink(UPLOAD_DIR):
                        return None
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), 'wb') as f:
                        upload.save(f)
        except OSError as e:
                print('save_upload:', e)
                return None
        return path

def is_unique_name(name):
        global leaderip
        try:
            u_keys = [x[0].split('/')[1] for x in get('usersinfo', '--prefix') if len(x[0].split('/')) > 1]
            g_keys = [x[0].split('/')[1] for x in get('usersigroup', '--prefix') if len(x[0].split('/')) > 1]
            # a volume is stored as <name>_<digits> (VolumeCreate* add a random id): compare its short name, the last key component
            # without that numeric suffix, exactly and case-sensitively (test 647: q048v never matched q048v_196171037).
            # The scripts use the same rule (nameinuse.sh).
            v_keys = [re.sub(r'_[0-9]+$', '', x[0].split('/')[-1]) for x in get('volumes', '--prefix') if len(x[0].split('/')) > 1]
            if name in u_keys or name in g_keys or name in v_keys:
                print("Invalid Name:", name)
                return 1000
        except Exception as e:
            print("is_unique_name error:", e)
        print("Valid Name:", name)
        return 0

# QSD5.324 (test 655): the home folder of a user. usersinfo/<user> = <uid>:<gid>:/<pool or NoHome>/<user>/<size>/<privileges...>
def home_userinfo(name):
        try:
            for key, val in get('usersinfo', '--prefix'):
                if str(key).split('/')[-1] == str(name) and len(str(key).split('/')) == 2:
                    return str(val)
        except Exception as e:
            print("home_userinfo error:", e)
        return None

def home_pool_of(name):
        info = home_userinfo(name)
        parts = info.split('/') if info else []
        return parts[1] if len(parts) > 1 else ''

# volumes/create type=HOME: the name must be an existing user (nouser) that has no home folder yet (hashome), and no other volume
# (short name, as nameinuse.sh) and no group may carry it (nameinuse). Returns (error, message) or (None, None).
def home_name_check(name):
        name = str(name)
        info = home_userinfo(name)
        if info is None:
            return 'nouser', 'there is no user '+name+': a home folder is made for an existing user'
        pool = home_pool_of(name)
        if pool and pool != 'NoHome':
            return 'hashome', 'user '+name+' already has a home folder (pool '+pool+')'
        try:
            v_keys = [re.sub(r'_[0-9]+$', '', x[0].split('/')[-1]) for x in get('volumes', '--prefix') if len(x[0].split('/')) > 1]
            g_keys = [x[0].split('/')[1] for x in get('usersigroup', '--prefix') if len(x[0].split('/')) > 1]
        except Exception as e:
            print("home_name_check error:", e)
            v_keys, g_keys = [], []
        if name in v_keys:
            return 'nameinuse', 'the name '+name+' is already used by a volume'
        if name in g_keys:
            return 'nameinuse', 'the name '+name+' is already used by a group'
        return None, None



def getalltime(renew='no'):
 global allinfo,alldsks, getalltimestamp, leaderip
 #if (getalltimestamp+30) < timestamp() or renew == 'yes':
 if (getalltimestamp+1) < timestamp() or renew == 'yes':
  alldsks = deepcopy(get('host','current'))
  allinfo = deepcopy(getall(leaderip, alldsks))
  getalltimestamp = timestamp()
 return

def resolvepool(name, wait=100):
 # The pool a request names (volumes/create, the home of users/UnixAddUser): the exact name or an alias ('P1' = the first
 # pool, a part of the name).  Never the free-disk pseudo pool 'pree'.  Right after a take-over the new leader answers the
 # API about 90 s before it has imported the pools; 'P1' then resolved to 'pree' and the request was accepted and lost
 # (test 648 step 2).  While the cluster lists no real pool, wait for one (at most <wait> s); otherwise answer at once.
 global allinfo
 until = timestamp() + wait
 while True:
  getalltime()
  if not name:
   return name
  real = [ p for p in allinfo.get('pools', {}) if p != 'pree' ]
  if name in real:
   return name
  for p in real:
   if name in p or name == 'P1' or ('q039p' in str(name) and allinfo['pools'][p].get('host') == 'dhcp206942'):
    return p
  if real or timestamp() > until:
   return name
  sleep(3)

# ---------------------------------------------------------------------------------------------------------------------------
# API keys (QSD5.308): named credentials for scripts and applications.  A key is NOT a system user (no unix user, group, home,
# no usersinfo/usersigroup entry, no console login); its name is the user name of the audit log and of the notifications.
# The key  qsk.<name>.<secret>  is passed as 'token'.  etcd (leader, synced to every node as the whole-etcd sync 'apikeys'):
#    apikeys/<name> = <access>/<status>/<created>/<createdby>/<lastused>/<revoked>/<salt>/<hash>     ('-' = empty)
# only a salted HMAC of the secret is stored; the key itself is shown once, on create/regenerate.
import hmac as _hmac, hashlib as _hashlib, secrets as _secrets
from etcdgetpy import etcdget as _getleader
from etcddel import etcddel as _delleader

APIKEY_NAME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_-]{2,31}$')
APIKEY_FAIL_MAX = 10                 # failed key attempts from one source IP ...
APIKEY_FAIL_WINDOW = 300             # ... within this many seconds lock that IP out ...
APIKEY_LOCKOUT = 300                 # ... for this many seconds
APIKEY_LASTUSED_EVERY = 60           # lastused is written at most once a minute per key
_apikey_fails = {}                   # ip -> [timestamps of failures]
_apikey_locked = {}                  # ip -> locked until
_apikey_lastwrite = {}               # name -> time of the last lastused write

# the key may never call these (key management, users, groups, privileges, joining, software, login session)
APIKEY_NEVER = ('/api/v1/users/uploadUsers', '/api/v1/groups/groupchange', '/api/v1/users/userchange', '/api/v1/users/userdel',
                '/api/v1/groups/groupdel', '/api/v1/groups/UnixAddgroup', '/api/v1/users/UnixAddUser', '/api/v1/users/usersauth',
                '/api/v1/user/changepass', '/api/v1/tenant/adduser', '/api/v1/hosts/joincluster', '/api/v1/software/update',
                '/api/v1/software/localFileUpdate', '/api/v1/software/setversion', '/api/v1/software/apply',
                '/api/v1/login/renewtoken', '/api/v1/logout', '/api/v1/replication/addpartner', '/api/v1/users/userhomechange',
                '/api/v1/hosts/evacuate')
# calls that change nothing: a 'read' key may call only these (every other call is a change call)
APIKEY_READ = ('/api/v1/volumes/connections', '/api/v1/software/versions', '/api/v1/hosts/allinfo', '/api/v1/pools/dgsinfo',
               '/api/v1/volumes/stats', '/api/v1/volumes/volumelist', '/api/v1/tenants/tenantinfo', '/api/v1/volumes/poolsinfo',
               '/api/v1/volumes/snapshots/snapshotsinfo', '/api/v1/volumes/CIFS/volumesinfo', '/api/v1/volumes/ISCSI/volumesinfo',
               '/api/v1/volumes/NFS/volumesinfo', '/api/v1/volumes/HOME/volumesinfo', '/api/v1/volumes/volumesinfo',
               '/api/v1/volumes/S3/volumesinfo',
               '/api/v1/pools/poolsinfo', '/api/v1/info/onedaylog', '/api/v1/info/logs', '/api/v1/info/commandlog',
               '/api/v1/info/cversion', '/api/v1/info/notification', '/api/v1/info/summary', '/api/v1/volumes/grouplist',
               '/api/v1/groups/grouplist', '/api/v1/users/userauths', '/api/v1/partners/partnerlist',
               '/api/v1/partners/freeport', '/api/v1/users/userlist', '/api/v1/groups/userlist', '/api/v1/users/grouplist',
               '/api/v1/hosts/getConfig', '/api/v1/hosts/getAllConfig', '/api/v1/login/test')

def _apikey_hash(salt, secret):
 return _hmac.new(salt.encode(), secret.encode(), _hashlib.sha256).hexdigest()

def _apikey_record(raw):
 # etcd value -> dict (None when it is not a key record)
 f = str(raw).split('/')
 if len(f) != 8:
  return None
 return {'access': f[0], 'status': f[1], 'created': f[2], 'createdby': f[3], 'lastused': f[4], 'revoked': f[5], 'salt': f[6], 'hash': f[7]}

def _apikey_value(rec):
 return '/'.join(str(rec[k]) or '-' for k in ('access','status','created','createdby','lastused','revoked','salt','hash'))

def apikeys_all():
 # name -> record, read from the leader's etcd (a revoke is effective at once, on whichever node the call arrives)
 keys = {}
 try:
  rows = _getleader(leaderip, 'apikeys/', '--prefix')
 except Exception:
  rows = get('apikeys/', '--prefix')
 for row in rows:
  if not isinstance(row, (tuple, list)) or len(row) < 2:
   continue
  rec = _apikey_record(row[1])
  if rec:
   keys[str(row[0]).split('/', 1)[1]] = rec
 return keys

def apikey_sync(name):
 # whole-etcd sync 'apikeys' (checksyncs.py): every node copies apikeys/* from the leader
 global myhost
 _delleader(leaderip, 'sync', 'apikeys_')
 stampv = 'apikeys_'+str(timestamp())
 put(leaderip, 'sync/apikeys/Add_'+name+'/request', stampv)
 put(leaderip, 'sync/apikeys/Add_'+name+'/request/'+myhost, stampv)

def apikey_put(name, rec):
 put(leaderip, 'apikeys/'+name, _apikey_value(rec))

# ---------------------------------------------------------------------------------------------------------------------------
# Login sessions.  etcd: login/<user> = <token>/<expiry>, token = 32 hex characters (UnixChkUser.setlogin).
# QSD5.344: the record was looked up and deleted with a filtered etcd read, which takes every record whose key or value CONTAINS
# the text: a user name or one character passed as a token.  Now only the whole token of exactly one record counts.
def login_record(token, rows=None):
 # (user, expiry) of the one login/<user> record that holds exactly this token, else None
 if not valid_token(token):
  return None
 found = []
 for row in (get('login/', '--prefix') if rows is None else rows):
  if not isinstance(row, (tuple, list)) or len(row) != 2:
   continue
  key, val = str(row[0]).split('/'), str(row[1]).split('/')
  if len(key) != 2 or key[0] != 'login' or not key[1] or len(val) != 2 or not re.fullmatch('[0-9]{1,12}', val[1]):
   continue
  if _hmac.compare_digest(val[0].encode('utf-8', 'replace'), token.encode()):
   found.append((key[1], int(val[1])))
 return found[0] if len(found) == 1 else None

def login_forget(token):
 # ends the session: this process, and the exact key login/<user> (this node's etcd and the leader's, where setlogin writes it)
 loggedusers.pop(token, None)
 for etcd in ('etcd', leaderip):
  try:
   rec = login_record(token, None if etcd == 'etcd' else _getleader(etcd, 'login/', '--prefix'))
   if rec:
    subprocess.run(['etcdctl', '--endpoints=http://'+etcd+':2379', 'del', 'login/'+rec[0]], stdout=subprocess.PIPE, timeout=20)
  except Exception:
   print('login_forget: no answer from the etcd at', etcd)

def end_sessions(user, keep=''):
 # QSD5.344: ends every session of this user but the one with the token 'keep': this process, and the exact key login/<user>
 for t in [t for t, v in list(loggedusers.items()) if v.get('user') == user and t != keep]:
  loggedusers.pop(t, None)
 for etcd in ('etcd', leaderip):
  try:
   rows = get('login/', '--prefix') if etcd == 'etcd' else _getleader(etcd, 'login/', '--prefix')
   if keep and any(len(x) == 2 and x[0] == 'login/'+user and x[1].split('/')[0] == keep for x in rows):
    continue
   subprocess.run(['etcdctl', '--endpoints=http://'+etcd+':2379', 'del', 'login/'+user], stdout=subprocess.PIPE, timeout=20)
  except Exception:
   print('end_sessions: no answer from the etcd at', etcd)

_userseen = {}                       # user -> time he was last found
def user_gone(user, every=0):
 # True when the user was deleted (by the API, a script or a sync).  One read shows both his records and admin's: without admin's
 # it was no good answer, and nobody is logged out for that.  every: seconds a found user is not looked up again
 if user in ('admin', 'system') or _userseen.get(user, 0) > timestamp()-every:
  return False
 try:
  keys = {x[0] for x in get('users', '--prefix') if len(x) == 2}
 except Exception:
  return False
 if 'usershash/admin' in keys and 'usersinfo/'+user not in keys and 'usershash/'+user not in keys:
  return True
 _userseen[user] = timestamp()
 return False

def apikey_clientip():
 try:
  return request.remote_addr or '-'
 except Exception:
  return '-'

def refused_row(code, level, user=''):
 # QSD5.344: the log row of a refused call, limited (refusedlog.py); the refused token itself is never logged
 who = refusedlog.due(code, apikey_clientip(), user)
 if who:
  logmsg.sendlog(code, level, 'system', who)

def apikey_refused(ip, name, why):
 now = timestamp()
 fails = [t for t in _apikey_fails.get(ip, []) if t > now-APIKEY_FAIL_WINDOW]
 fails.append(now)
 _apikey_fails[ip] = fails
 try:
  if len(fails) <= APIKEY_FAIL_MAX:
   logmsg.sendlog('ApiKeyfa0', 'warning', 'system', str(name)[:40] or '-', ip)
  if len(fails) == APIKEY_FAIL_MAX:
   logmsg.sendlog('ApiKeyfa1', 'warning', 'system', ip)
 except Exception:
  pass
 if len(fails) >= APIKEY_FAIL_MAX:
  _apikey_locked[ip] = now+APIKEY_LOCKOUT
 return {'response': 'baduser'}

def apikey_good(token):
 # True when token is an active key (reads only: a failure is not counted here)
 parts = str(token).split('.', 2)
 if len(parts) != 3 or parts[0] != 'qsk' or not APIKEY_NAME_RE.match(parts[1]) or len(parts[2]) < 32:
  return False
 rec = apikeys_all().get(parts[1])
 return bool(rec) and _hmac.compare_digest(_apikey_hash(rec['salt'], parts[2]), rec['hash']) and rec['status'] == 'active'

def apikey_authenticate(data):
 # returns (None, data prepared) when the key is good, else (reply, None)
 ip = apikey_clientip()
 now = timestamp()
 if _apikey_locked.get(ip, 0) > now:
  return {'response': 'baduser'}, None
 token = str(data.get('token', ''))
 parts = token.split('.', 2)
 if len(parts) != 3 or parts[0] != 'qsk' or not APIKEY_NAME_RE.match(parts[1]) or len(parts[2]) < 32:
  # only a well formed name is logged: in a malformed key the second part may be the secret
  return apikey_refused(ip, parts[1] if len(parts) == 3 and APIKEY_NAME_RE.match(parts[1]) else '-', 'malformed'), None
 name, secret = parts[1], parts[2]
 rec = apikeys_all().get(name)
 if not rec:
  return apikey_refused(ip, name, 'unknown'), None
 if not _hmac.compare_digest(_apikey_hash(rec['salt'], secret), rec['hash']) or rec['status'] != 'active':
  return apikey_refused(ip, name, 'bad'), None
 path = request.path
 if path.startswith('/api/v1/apikeys/') or path in APIKEY_NEVER:
  return {'response': 'error', 'message': 'not allowed for an API key'}, None
 if rec['access'] != 'write' and path not in APIKEY_READ:
  return {'response': 'error', 'message': 'key is read only'}, None
 _apikey_fails.pop(ip, None)
 if _apikey_lastwrite.get(name, 0)+APIKEY_LASTUSED_EVERY < now:
  _apikey_lastwrite[name] = now
  rec['lastused'] = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
  try:
   apikey_put(name, rec)
  except Exception:
   pass
 data['user'] = name
 data['response'] = name
 data['keyaccess'] = rec['access']
 return None, data

def apikey_manager(data):
 # None when the caller (a logged in user, never a key) may manage keys, else the reply
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('keyaccess') or not has_privilege('UserPrivilegesch', data['user']):
  return {'response': 'error', 'message': 'not authorized'}
 return None

def apikey_nameclash(name):
 if name in ('admin', 'system', 'root'):
  return True
 try:
  if name in [u['name'].replace('usersinfo/', '') for u in etcdgetjson(leaderip, 'usersinfo', '--prefix')]:
   return True
  if name in [str(g[0]) for g in getgroups()]:
   return True
 except Exception as e:
  print('apikey_nameclash:', e)
 return False

def apikey_newsecret(rec):
 secret = _secrets.token_urlsafe(30)
 rec['salt'] = _secrets.token_hex(16)
 rec['hash'] = _apikey_hash(rec['salt'], secret)
 return secret

def apikey_access(value, default='read'):
 value = str(value or default).lower()
 return value if value in ('read', 'write') else None

def login_required(f):
 global loggedusers
 @wraps(f)
 def decorated_function(*args, **kwargs):
  global loggedusers
  data = request.args.to_dict()
  if 'disks[]' in data:
   data['disks'] = request.args.getlist('disks[]')
   del data['disks[]']
  if 'cache[]' in data:
   data['cache'] = request.args.getlist('cache[]')
   del data['cache[]']
  if 'cache_disks[]' in data:
   data['cache_disks'] = request.args.getlist('cache_disks[]')
   del data['cache_disks[]']


  for dat in data:
   if isinstance(data[dat], str):
    data[dat] = data[dat].replace(' ','')
   elif isinstance(data[dat], list):
    data[dat] = [ x.replace(' ','') for x in data[dat] ]
  data['response'] = 'baduser'
  data.pop('keyaccess', None)     # set by apikey_authenticate only, never by the caller
  if 'token' not in data or not data['token']:
   return jsonify({'response': 'baduser'}), 200
  if str(data.get('token', '')).startswith('qsk.'):
   reply, keydata = apikey_authenticate(data)
   if reply is not None:
    return reply
   return f(keydata)
  if data['token'] in loggedusers:
   if loggedusers[data['token']]['timestamp'] > timestamp():
    if user_gone(loggedusers[data['token']]['user'], 10):
     end_sessions(loggedusers[data['token']]['user'])
     return f({'response':'baduser'})
    data['user'] = loggedusers[data['token']]['user']
    data['response'] = data['user'] 
    return f(data)
   else:
    try:
        refused_row('Lognsa0','warning',loggedusers[data['token']]['user'])
        return f({'response':'baduser'})
    except:
        return f({'response':'baduser'})
  else:
   try:
    refused_row('Lognno0','warning')
    return f({'response':'baduser'})
   except:
    return f({'response':'baduser'})
 return decorated_function

COMMAND_LOG_PATH = '/TopStordata/cmdaudit.log'

# QSD5.323 (test 653): iSCSI CHAP. The secret never leaves this process in clear: it is checked here, encrypted (openssl, the
# key and the secret on pipes/environment, never on a command line) and travels as 'chapE_<base64url>' in the chappas slot of
# VolumeCreateISCSI / VolumeChangeISCSI. The owner node keeps it root-only in /<pool>/.chap.<volume> (mode 600, moves with the
# pool) and records only the placeholder 'CHAPset' in etcd and /<pool>/iscsi.<volume>; 'NoCHAP' = no CHAP. A record with any
# other chappas value (the old built-in user/secret every LUN got) is a LUN without CHAP, exactly as it worked before.
CHAP_NONE = 'NoCHAP'
CHAP_SET = 'CHAPset'
CHAP_ENC = 'chapE_'
_CHAP_CHARS = re.compile(r'^[A-Za-z0-9._:@-]+$')
_CHAP_KEY = '#skMe22chap'
_SECRET_KEYS = ('chappas', 'token', 'dompass', 'password', 'pass', 'newpass', 'oldpass')
_SECRET_RE = re.compile(r'((?:chappas|dompass|[A-Za-z]*pass(?:word)?|phrase|token)=)[^&\s"\']+', re.I)
# QSD5.344: secrets that are no key=value: a login record's token, an API key, a stored password, the arguments of encthis/decthis
_SECRET_TEXT = [(re.compile(r'\b[0-9a-f]{32}(?=/[0-9]{9,})'), '***'), (re.compile(r'(qsk\.[A-Za-z][A-Za-z0-9_-]{2,31}\.)[A-Za-z0-9_-]+'), r'\1***'),
                (re.compile(r'(usershash(?:adm)?/\S+ )\S+'), r'\1***'), (re.compile(r'((?:enc|dec)this\.sh \S+ )\S+'), r'\1***')]

def mask_secrets(text):
 # masks key=value secrets in a URL / command text and the encrypted CHAP form
 text = _SECRET_RE.sub(r'\1***', str(text))
 for pat, new in _SECRET_TEXT:
  text = pat.sub(new, text)
 return re.sub(CHAP_ENC+r'[A-Za-z0-9_=-]+', CHAP_ENC+'***', text)

def _secret_key(k):
 return k.lower() in _SECRET_KEYS or 'pass' in k.lower() or 'phrase' in k.lower()

def hide(text, data=None):
 # QSD5.344: mask_secrets, and the secret values of the running request (and of data) wherever they stand in the text
 text = mask_secrets(text)
 vals = set()
 try:
  pairs = list(dict(data or {}).items())
  if flask.has_request_context():
   pairs += [(k, v) for k in request.values for v in request.values.getlist(k)]
  for k, v in pairs:
   if v and isinstance(v, str) and _secret_key(k):
    vals.update((v, v.replace(' ', ''), repr(v)[1:-1]))
 except Exception:
  return '<not shown>'
 for v in sorted(vals-{''}, key=len, reverse=True):
  text = text.replace(v, '***')
 return text

def masked(data):
 # a printable copy of a request dict with the secrets masked
 try:
  return {k: ('***' if _secret_key(k) else v) for k, v in dict(data).items()}
 except Exception:
  return '<request>'

def chap_on(chappas):
 return str(chappas) == CHAP_SET or str(chappas).startswith(CHAP_ENC)

def chap_check(chapuser, chappas):
 # '' (both empty) = no CHAP; returns (error, message) or (None, None)
 if not chapuser and not chappas:
  return None, None
 if not chapuser or not chappas:
  return 'chapincomplete', 'CHAP needs both chapuser and chappas (or neither for no CHAP): nothing changed'
 if not _CHAP_CHARS.match(chapuser) or not _CHAP_CHARS.match(chappas):
  return 'invalid character', 'invalid character in chapuser or chappas (allowed: letters, digits and . _ : @ -): nothing changed'
 if len(chapuser) > 223 or chapuser in (CHAP_NONE, CHAP_SET):
  return 'invalid chapuser', 'chapuser must be 1-223 characters and not a reserved word: nothing changed'
 if not 12 <= len(chappas) <= 16 or chappas in (CHAP_NONE, CHAP_SET) or chappas.startswith(CHAP_ENC):
  return 'invalid length', 'chappas must be 12 to 16 characters: nothing changed'
 return None, None

def chap_encrypt(secret):
 env = dict(os.environ)
 env['TSCHAPK'] = _CHAP_KEY
 out = subprocess.run(['openssl', 'enc', '-e', '-aes-256-ctr', '-pbkdf2', '-base64', '-A', '-pass', 'env:TSCHAPK'],
  input=secret.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env).stdout.decode().strip()
 if not out:
  return None
 return CHAP_ENC+out.replace('+', '-').replace('/', '_').rstrip('=')

def chap_mixcheck(ipaddress, volname, chapuser):
 # all LUNs of one portal address share one LIO target portal group (tpg1): its authentication switch is for every initiator
 # of the address. So one address carries either only LUNs without CHAP or only CHAP LUNs of one chapuser.
 for v, rec in allinfo.get('volumes', {}).items():
  if v == volname or 'ISCSI' not in str(rec.get('prot', '')) or str(rec.get('ipaddress')) != str(ipaddress):
   continue
  other = rec.get('chapuser') if chap_on(rec.get('chappas')) else ''
  if bool(other) != bool(chapuser):
   return 'chapmix', 'address '+str(ipaddress)+' already serves LUN '+v+(' with CHAP' if other else ' without CHAP')+': one address carries only CHAP LUNs or only LUNs without CHAP (nothing changed)'
  if other and other != chapuser:
   return 'chapmix', 'address '+str(ipaddress)+' already serves CHAP LUN '+v+' with another chapuser: one address has one chapuser (nothing changed)'
 return None, None

def record_command(data, endpoint, method, commands=None):
 try:
  user = data.get('user')
  if not user:
   return
  excluded = ('response', 'user', 'token', 'keyaccess', 'chappas')
  params = dict()
  for k in data:
   if k in excluded:
    continue
   if _secret_key(k):
    continue
   params[k] = data[k]
  commands = [hide(c, data) for c in (commands or [])]
  entry = {
   'date': datetime.now().strftime('%m/%d/%Y'),
   'time': datetime.now().strftime('%H:%M:%S'),
   'ts': timestamp(),
   'user': user,
   'source': 'apikey' if data.get('keyaccess') else 'login',
   'host': hostname(),
   'endpoint': endpoint,
   'method': method,
   'params': params,
   'commands': commands or [],
  }
  with open(COMMAND_LOG_PATH, 'a') as fh:
   fh.write(json.dumps(entry)+'\n')
  try:
   os.chmod(COMMAND_LOG_PATH, 0o600)
  except Exception:
   pass
 except:
  pass

def get_command_log(user=None, limit=200):
 if not os.path.exists(COMMAND_LOG_PATH):
  return []
 with open(COMMAND_LOG_PATH) as fh:
  rows = fh.readlines()[-5000:]
 entries = []
 for row in reversed(rows):
  row = row.strip()
  if not row:
   continue
  try:
   entry = json.loads(row)
  except:
   continue
  if user and entry.get('user') != user:
   continue
  # QSD5.323 (test 653): entries written before the fix may hold a CHAP secret: never in the answer
  try:
   if isinstance(entry.get('params'), dict):
    entry['params'] = {k: v for k, v in entry['params'].items() if not _secret_key(k)}
   entry['commands'] = [mask_secrets(c) for c in entry.get('commands') or []]
  except Exception:
   pass
  entries.append(entry)
  if len(entries) >= limit:
   break
 return entries

def audit_command(f):
 @wraps(f)
 def decorated_function(data, *args, **kwargs):
  _cmdctx.commands = []
  try:
   result = f(data, *args, **kwargs)
  finally:
   cmds = getattr(_cmdctx, 'commands', [])
   _cmdctx.commands = None
   try:
    record_command(data, request.path, request.method, cmds)
   except:
    pass
  return result
 return decorated_function

import hashlib as _hashlib

DEBOUNCE_SECONDS = 3
DEBOUNCE_INFLIGHT_MAX = 180      # an in-flight entry older than this is stale (request lost): no longer blocks
DEBOUNCE_MAX_ENTRIES = 2000      # bound on the memory of the table
DEBOUNCE_PATHS = set('/api/v1/'+x for x in (
 'apikeys/create apikeys/regenerate apikeys/revoke apikeys/delete users/uploadUsers software/setversion software/apply '
 'software/update software/localFileUpdate pools/delpool pools/addtopool pools/delcachespares pools/newpool '
 'pools/updatecache pools/actionOnDisk groups/groupchange replication/addpartner users/userchange '
 'volumes/snapshots/create volumes/create user/changepass hosts/config hosts/joincluster hosts/evacuate '
 'volumes/snapshots/snaprollback volumes/snapshots/perioddelete volumes/snapshots/snapshotdel volumes/volumeactive '
 'volumes/volumedel groups/groupdel partners/partnerdel users/userdel groups/UnixAddgroup partners/AddPartner '
 'tenant/adduser users/UnixAddUser volumes/config users/usersauth').split())
_DEBOUNCE_IGNORE_ARGS = {'token', 'nodebounce', 'timestamp', 'time', 'ts', 't', '_', 'nonce', 'requestid', 'reqid', 'rand'}
_debounce_tbl = {}               # key -> ['inflight'|'done', time]  (done: expiry time)
_debounce_lock = threading.Lock()

def _tokenid(token):      # stands for a token in the table and in the log line
    return _hashlib.sha256(token.encode('utf-8', 'replace')).hexdigest()[:12]

def _debounce_key():
    token = str(request.values.get('token', ''))
    if token.startswith('qsk.'):
        name = token.split('.')[1]
        who = 'key:'+(name if APIKEY_NAME_RE.match(name) and token.count('.') > 1 else '-')+':'+_tokenid(token)
    else:
        try:
            who = 'user:'+str(loggedusers[token]['user'])
        except Exception:
            who = 'tok:'+_tokenid(token)
    items = []
    for k in sorted(request.values.keys()):
        if k in _DEBOUNCE_IGNORE_ARGS:
            continue
        items.append((k, sorted(request.values.getlist(k))))
    body = request.get_data(cache=True) if request.is_json else b''
    h = _hashlib.sha1(repr(items).encode('utf-8', 'replace')+body).hexdigest()
    return who+'|'+request.path+'|'+h

def _debounce_exempt():
    if str(request.values.get('nodebounce', '')) != '1':
        return False
    return str(request.values.get('token', '')).startswith('qsk.') or request.remote_addr in ('127.0.0.1', '::1')

@app.before_request
def debounce_before():
    g.debounce_key = None
    try:
        return _debounce_before()
    except Exception:       # the guard itself can never fail a request: fail open
        g.debounce_key = None
        return None

def _debounce_before():
    if request.method not in ('GET', 'POST') or request.path not in DEBOUNCE_PATHS or _debounce_exempt():
        return None
    key = _debounce_key()
    now = time.time()
    with _debounce_lock:
        if len(_debounce_tbl) > DEBOUNCE_MAX_ENTRIES//2:
            for k in [k for k, v in _debounce_tbl.items() if (v[0] == 'done' and v[1] < now) or (v[0] == 'inflight' and v[1]+DEBOUNCE_INFLIGHT_MAX < now)]:
                del _debounce_tbl[k]
            if len(_debounce_tbl) > DEBOUNCE_MAX_ENTRIES:
                _debounce_tbl.clear()
        cur = _debounce_tbl.get(key)
        if cur and ((cur[0] == 'done' and cur[1] > now) or (cur[0] == 'inflight' and cur[1]+DEBOUNCE_INFLIGHT_MAX > now)):
            dup = True
        else:
            dup = False
            _debounce_tbl[key] = ['inflight', now]
            g.debounce_key = key
    if dup:
        line = 'Debounce: duplicate request ignored %s %s' % (request.path, key.split('|')[0])
        print(line, flush=True)
        try:
            with open('/TopStordata/flask_debounce.log', 'a') as f:
                f.write(line + '\n')
        except Exception:
            pass
        return jsonify({'response': 'duplicate', 'message': 'duplicate request ignored (debounce)'})
    return None

def _debounce_failed(resp):
    if resp.status_code >= 400:
        return True
    try:
        d = resp.get_json(silent=True)
    except Exception:
        d = None
    if isinstance(d, dict):
        r = str(d.get('response', ''))
        return 'baduser' in r or r == 'error' or 'error' in d
    return False

@app.after_request
def debounce_after(resp):
    try:
        key = getattr(g, 'debounce_key', None)
        if key:
            g.debounce_key = None
            with _debounce_lock:
                if _debounce_failed(resp):
                    _debounce_tbl.pop(key, None)
                else:
                    _debounce_tbl[key] = ['done', time.time()+DEBOUNCE_SECONDS]
    except Exception:
        pass
    return resp

@app.teardown_request
def debounce_teardown(exc):
    try:
        key = getattr(g, 'debounce_key', None)
        if key:      # no after_request ran (unhandled exception): a failed request does not block a retry
            with _debounce_lock:
                _debounce_tbl.pop(key, None)
    except Exception:
        pass

# parameter, TypeError of a None, ...) and every 404/405/413/415 answers JSON, the trace goes to the log only.
# 3) subprocess.run gets a default timeout, so a hung zfs/etcd command frees the worker.
MAX_BODY_BYTES = 2*1024*1024
MAX_BODY_UPLOAD = 1024*1024*1024         # software/localFileUpdate, users/uploadUsers
MAX_VALUE_LEN = 1000
LONG_VALUE_KEYS = {'users', 'groups', 'auths', 'initiators', 'tochange', 'disks', 'cache', 'cache_disks', 'dompass', 'cacheids'}
SECRET_KEYS = {'token', 'pass', 'Password', 'password', 'dompass', 'oldpass', 'newpass'}
# required parameters per path (presence); keys in NONEMPTY_KEYS must also be non-empty
REQUIRED_PARAMS = {'/api/v1/'+p: v.split() for p, v in {
 'software/setversion': 'version', 'software/apply': 'version', 'pools/delpool': 'pool', 'pools/addtopool': 'pool redundancy',
 'pools/newpool': 'redundancy', 'pools/updatecache': 'host', 'pools/actionOnDisk': 'action actualdisk pool',
 'volumes/snapshots/snaprollback': 'name',
 'volumes/snapshots/perioddelete': 'name', 'volumes/snapshots/snapshotdel': 'name', 'volumes/create': 'type name ipaddress',
 'volumes/volumedel': 'name type', 'volumes/volumeactive': 'name active', 'volumes/config': 'type volume',
 'hosts/evacuate': 'name', 'users/usersauth': 'auths tochange', 'users/userauths': 'username', 'groups/UnixAddgroup': 'name users',
 'groups/groupdel': 'name', 'users/userdel': 'name tenant', 'users/UnixAddUser': 'name', 'partners/partnerdel': 'name',
 'partners/AddPartner': 'alias ip port type', 'tenant/adduser': 'name tenant', 'users/grouplist': 'tenant',
 'hosts/getConfig': 'nodeName', 'users/userhomechange': 'name', 'user/changepass': 'username password'}.items()}
# snapshots/create needs a different set per snapsel (QSD5.324: Minutely/Hourly/Weekly send no name)
SNAPSEL_REQUIRED = {'Once': 'name volume pool', 'Minutely': 'volume pool every keep', 'Hourly': 'volume pool sminute every keep',
                    'Weekly': 'volume pool stime every keep'}
NONEMPTY_KEYS = {'name', 'pool', 'volume', 'type', 'version', 'nodeName', 'username', 'alias', 'ip', 'host', 'action',
                 'actualdisk', 'redundancy', 'tenant'}
NUMERIC_KEYS = {'port': r'\d+', 'portalport': r'\d+', 'userid': r'\d+', 'useable': r'\d+(\.\d+)?'}
# names that end up in a shell command line: no shell metacharacters, no path, no leading '-'
SHELLSAFE_KEYS = {'name', 'pool', 'volume', 'owner', 'type', 'alias', 'nodeName', 'username', 'host', 'tenant', 'receiver',
                  'cluster', 'redundancy', 'action', 'version'}
_SHELL_BAD = re.compile(r'[;|&$`<>\\"\'\n\r\x00*?(){}\[\]]|\.\.')
_PATH_BAD_KEYS = {'name', 'pool', 'volume', 'owner', 'alias', 'username', 'tenant', 'receiver'}

# QSD5.326 (test 657 step 4): volume types this system can create. Any other type (the S3 Buckets page sends 'S3'; there is no
# S3/MinIO backend and no /TopStor/VolumeCreateS3) used to be queued as /TopStor/VolumeCreate<type> and answered like an accepted
# request. Such a request is refused honestly, before anything is checked or queued; volumedel/volumeactive/config of S3 likewise.
VOLUME_CREATE_TYPES = ('CIFS', 'CIFSdom', 'NFS', 'ISCSI', 'HOME')
VOLUME_TYPE_PATHS = ('/api/v1/volumes/create', '/api/v1/volumes/volumedel', '/api/v1/volumes/volumeactive', '/api/v1/volumes/config')

def volume_type_refusal(path, vtype):
    # None when the type may go on, else the refusal dict (response error, error notsupported, nothing queued)
    vtype = str(vtype or '').strip()
    if not vtype or path not in VOLUME_TYPE_PATHS:
        return None
    if path == '/api/v1/volumes/create':
        if vtype in VOLUME_CREATE_TYPES and os.path.exists('/TopStor/VolumeCreate'+vtype):
            return None
    elif vtype.upper() != 'S3':
        return None
    what = 'S3 bucket volumes' if vtype.upper() == 'S3' else vtype+' volumes'
    return {'response': 'error', 'error': 'notsupported', 'type': vtype,
            'message': what+' are not supported on this system: nothing '+('created' if path.endswith('/create') else 'changed')}

def _err(msg, **kw):
    d = {'response': 'error', 'message': msg}
    d.update(kw)
    return jsonify(d)

def _token_ok(token):
    try:
        if token.startswith('qsk.'):     # QSD5.344: the prefix alone counted as a login here
            return _apikey_locked.get(apikey_clientip(), 0) <= timestamp() and apikey_good(token)
        return token in loggedusers and loggedusers[token]['timestamp'] > timestamp()
    except Exception:
        return False

@app.before_request
def guard_before():
    try:
        return _guard_before()
    except Exception:       # never fail a request because of the guard: the handlers still have their own checks
        return None

def _guard_before():
    path = request.path
    if not path.startswith('/api/v1/') or request.method not in ('GET', 'POST'):
        return None
    limit = MAX_BODY_UPLOAD if path in ('/api/v1/software/localFileUpdate', '/api/v1/users/uploadUsers') else MAX_BODY_BYTES
    if (request.content_length or 0) > limit:
        return _err('request too large')
    if path in ('/api/v1/getAllConfig', '/api/v1/hosts/getAllConfig', '/api/v1/software/update', '/api/v1/software/localFileUpdate'):
        g.cmd_timeout = 900
    args = request.args
    for k in args.keys():
        if k in SECRET_KEYS and k != 'token':
            continue
        for v in args.getlist(k):
            if len(v) > (20000 if k in LONG_VALUE_KEYS else MAX_VALUE_LEN):
                return _err('parameter too long: '+k)
    token = str(args.get('token', ''))
    if path in ('/api/v1/login', '/api/v1/login/test', '/api/v1/logout') or not _token_ok(token):
        return None          # login_required answers baduser in its own format
    refusal = volume_type_refusal(path, args.get('type'))
    if refusal:
        return jsonify(refusal)
    req = REQUIRED_PARAMS.get(path, ())
    if path == '/api/v1/volumes/snapshots/create':
        req = ['snapsel'] + SNAPSEL_REQUIRED.get(args.get('snapsel'), 'volume pool').split()
    for k in req:
        v = args.get(k)
        if v is None or (k in NONEMPTY_KEYS and not str(v).strip()):
            return _err('missing parameter: '+k)
    for k, pat in NUMERIC_KEYS.items():
        v = args.get(k)
        if v not in (None, '') and not re.fullmatch(pat, str(v).strip()):
            return _err('parameter must be a number: '+k)
    if path == '/api/v1/pools/newpool':
        has_disks = bool(args.getlist('disks[]') or args.getlist('disks') or args.get('disks'))
        has_useable = bool(args.get('useable'))
        if not has_disks and not has_useable:
            return _err('missing parameter: useable')
        if args.get('redundancy') and args.get('redundancy') not in ('mirror', 'raid10', 'raid5', 'raid6', 'raid50', 'raid60', 'single'):
            return _err('internal error')
    if path in DEBOUNCE_PATHS:
        for k in SHELLSAFE_KEYS:
            for v in args.getlist(k):
                v = str(v)
                if _SHELL_BAD.search(v) or v.startswith('-') or (k in _PATH_BAD_KEYS and ('/' in v or '\\' in v)):
                    return _err('invalid character in parameter: '+k)
    return None

_orig_subprocess_run = subprocess.run
def _run_with_timeout(*a, **kw):
    if kw.get('timeout') is None:
        try:
            kw['timeout'] = getattr(g, 'cmd_timeout', 120) if flask.has_request_context() else 120
        except Exception:
            kw['timeout'] = 120
    return _orig_subprocess_run(*a, **kw)
subprocess.run = _run_with_timeout

@app.errorhandler(Exception)
def safety_net(exc):
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        msgs = {400: 'bad request', 404: 'not found', 405: 'method not allowed', 413: 'request too large',
                415: 'unsupported content type'}
        return _err(msgs.get(exc.code, 'request refused')), (exc.code if exc.code in msgs else 400)
    try:
        print('Unhandled exception in', request.method, request.path, '\n', hide(traceback.format_exc()))
    except Exception:
        pass
    if isinstance(exc, KeyError):
        k = str(exc.args[0]) if exc.args else ''
        if k == 'token':
            return jsonify({'response': 'baduser'})
        return _err('missing parameter: '+k)
    if isinstance(exc, subprocess.TimeoutExpired):
        return _err('the command timed out')
    if isinstance(exc, BadWord):
        return _err(str(exc), error='badfield')
    if isinstance(exc, (TypeError, ValueError, IndexError, AttributeError)):
        return _err('invalid or missing parameter')
    return _err('internal error')




@app.route('/api/v1/apikeys/list', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_list(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 allkeys = []
 for name, rec in sorted(apikeys_all().items()):
  allkeys.append({'name': name, 'access': rec['access'], 'status': rec['status'], 'created': rec['created'],
                  'createdby': rec['createdby'], 'lastused': rec['lastused'], 'revoked': rec['revoked']})
 return {'response': 'Ok', 'allkeys': allkeys}

@app.route('/api/v1/apikeys/create', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_create(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 access = apikey_access(data.get('access'))
 if not APIKEY_NAME_RE.match(name):
  return {'response': 'error', 'message': 'name must be 3-32 characters: letters, digits, _ or -, starting with a letter'}
 if access is None:
  return {'response': 'error', 'message': 'access must be read or write'}
 if name in apikeys_all():
  return {'response': 'error', 'message': 'a key with this name already exists'}
 if apikey_nameclash(name):
  return {'response': 'error', 'message': 'the name is already used by a user or a group'}
 rec = {'access': access, 'status': 'active', 'created': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
        'createdby': data['user'], 'lastused': '-', 'revoked': '-', 'salt': '', 'hash': ''}
 secret = apikey_newsecret(rec)
 apikey_put(name, rec)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1000', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name, 'access': access, 'key': 'qsk.'+name+'.'+secret}

@app.route('/api/v1/apikeys/regenerate', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_regenerate(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 rec = apikeys_all().get(name)
 if not rec:
  return {'response': 'error', 'message': 'no such key'}
 access = apikey_access(data.get('access'), rec['access'])
 if access is None:
  return {'response': 'error', 'message': 'access must be read or write'}
 rec.update({'access': access, 'status': 'active', 'revoked': '-', 'lastused': '-',
             'created': datetime.now().strftime('%Y-%m-%dT%H:%M:%S'), 'createdby': data['user']})
 secret = apikey_newsecret(rec)
 apikey_put(name, rec)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1001', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name, 'access': access, 'key': 'qsk.'+name+'.'+secret}

@app.route('/api/v1/apikeys/revoke', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_revoke(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 rec = apikeys_all().get(name)
 if not rec:
  return {'response': 'error', 'message': 'no such key'}
 rec['status'] = 'revoked'
 rec['revoked'] = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
 apikey_put(name, rec)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1002', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name, 'status': 'revoked'}

@app.route('/api/v1/apikeys/delete', methods=['GET','POST'])
@login_required
@audit_command
def apikeys_delete(data):
 refused = apikey_manager(data)
 if refused:
  return refused
 name = str(data.get('name', ''))
 if name not in apikeys_all():
  return {'response': 'error', 'message': 'no such key'}
 _delleader(leaderip, 'apikeys/'+name)
 apikey_sync(name)
 logmsg.sendlog('ApiKey1003', 'info', data['user'], name)
 return {'response': 'Ok', 'name': name}


@app.route('/api/v1/users/uploadUsers', methods=['GET','POST'])
@login_required
@audit_command
def uploadUsers(data):
    global allgroups, leaderip, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    refusal = no_privilege('Box_Users', data)
    if refusal:
      return refusal
    uploaded_file = request.files['file']
    if uploaded_file.filename != '':
      filePath = save_upload(uploaded_file)
      if not filePath:
        logmsg.sendlog('Unlin1026', 'error', data["user"])
        return {'response': data['response'], 'error': 'badfilename'}
      cmdline = 'python /TopStor/UsersMassAddition.py '+ leaderip +' '+ data['user'] + ' ' + myhost + ' ' + filePath
      postchange(cmdline)
      logmsg.sendlog('Unlin1025', 'info', data["user"])
      return {"data":data}
    else:
      logmsg.sendlog('Unlin1026', 'error', data["user"])
      return 'Error while uploading file!'


class BadWord(ValueError):
 pass

def postchange(cmndstring,host='leader'):
 global leaderip, myhost, myhostip
 # QSD5.344: the words are separated by blanks (login_required takes the blanks out of every field).  The scripts read them with
 # awk, which also splits at a tab or a new line: a field with one shifted all words after it, the name of the user too
 if re.search(r'[\x00-\x1f\x7f]', cmndstring):
  raise BadWord('a field holds a tab, a new line or another control character: nothing queued')
 z= [x for x in cmndstring.split(' ') if x]
 if 'leader' in host:
    host=myhost
 msg={'req': 'Pumpthis', 'reply':z}
 if myhost in host:
     ownerip=myhostip
 else:
    try:
        ownerip=get('ready/'+host,'--prefix')[0][1]
    except:
        return 'host is not ready'
 with open('/TopStordata/tempdata','a') as f:
  f.write(hide(str((ownerip, str(msg),'recvreply',myhost)))+'\n')
 sendhost(ownerip, str(msg),'recvreply',myhost,logreq=hide(str(msg)))
 return 'queued'

def dict_factory(cursor, row):
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d

def getusers():
 global leaderip
 userlst = etcdgetjson(leaderip,'usersinfo','--prefix') 
 uid = 0
 users = []
 for user in userlst:
  username = user['name'].replace('usersinfo/','')
  users.append([username,str(uid)]) 
  uid += 1
 return users

def getgroups():
 global leaderip
 groupslst = etcdgetjson(leaderip, 'usersigroup','--prefix') 
 gid = 0
 groups = []
 for group in groupslst:
  grpusers = group['prop'].split('/')[2]
  groupname = group['name'].replace('usersigroup/','')
  groups.append([groupname,str(gid), grpusers]) 
  gid += 1
 return groups

@app.route('/', methods=['GET'])
def home():
    return '''<h1>Distant Reading Archive</h1>
<p>A prototype API for distant reading of science fiction novels.</p>'''

def gettenants():
 global leaderip
 vols = get('vol','/NFS/')
 volinfo = []
 pid = 0
 for vol in vols:
  if 'active' not in vol[1]:
    continue
  volinfo.append({'id':pid, 'pool': vol[0].split('/')[3], 'text':vol[0].split('/')[4]})
  pid += 1
 return volinfo

def getpools():
 global pooldict, leaderip
 pools = get('pools/','--prefix')
 poolinfo = []
 pid = 0
 for pool in pools:
  poolinfo.append({'id':pid, 'owner': pool[1], 'text':pool[0].split('/')[1]})
  pid += 1
  pooldict[pool[0].split('/')[1]] = {'id': pid, 'owner': pool[1] }
 return poolinfo

@app.route('/api/v1/volumes/connections', methods=['GET','POST'])
@login_required
@audit_command
def getconns(data):
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # pace/activeusers.py (zfsping looper, every node) writes connections/<host>/<volume> = json list of
 # {volume, user, device (= client ip), proto (SMB|NFS|iSCSI)} for the shares that node serves
 conndict =  {}
 conndict['connections'] = []
 for key, val in get('connections/','--prefix'):
  if len(key.split('/')) != 3:
   continue
  try:
   entries = json.loads(val)
  except Exception:
   continue
  for entry in entries if isinstance(entries, list) else []:
   if isinstance(entry, dict):
    conndict['connections'].append({'volume': entry.get('volume', key.split('/')[2]), 'user': entry.get('user', ''),
                                     'device': entry.get('device', ''), 'proto': entry.get('proto', '')})
 conndict['response'] = data['response']
 return conndict 


@app.route('/api/v1/software/setversion', methods=['GET','POST'])
@login_required
@audit_command
def setversion(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 versions = getversions()
 if data['version'] in versions['versions'] and data['version'] not in versions['current']:
  cmdline = '/TopStor/updateversion '+data['version']
  postchange(cmdline)
 return data 

@app.route('/api/v1/software/versions', methods=['GET','POST'])
@login_required
@audit_command
def versions(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 res = getversions()
 res['response'] = data['response']
 return res

@app.route('/api/v1/software/apply', methods=['GET','POST'])
@login_required
@audit_command
def swapply(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 refusal = no_privilege('Uploadch', data)
 if refusal:
  return refusal
 # QSD5.344: only a version that software/versions offers ('<name>, <date>, <commit>'): any text went to the script
 version = data['version'].split(',')[0]
 if version not in [ x['text'].split(',')[0].strip() for x in getversions()['versions'] ]:
  return {'response': data['response'], 'error': 'noversion', 'message': 'this version is not offered: nothing changed'}
 cmdline = '/TopStor/systemcheckout.sh '+version+' '+data['response']+' '+'hi1'
 postchange(cmdline)
 versionlst = versions(data)
 versionlst['response'] = data['response']
 return versionlst


#@app.route('/api/v1/hosts/info', methods=['GET','POST'])
def hostsinfo():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts
 allhosts = Hostsconfig.getall()
 return jsonify(allhosts)

@app.route('/api/v1/hosts/allinfo', methods=['GET','POST'])
@login_required
@audit_command
def hostsallinfo(data):
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 hostsinfo()
 hostslost()  
 hostspossible()
 return jsonify({'all': allhosts, 'active': activehosts, 'ready':readyhosts, 'possible':possiblehosts, 'lost':losthosts})


#@app.route('/api/v1/hosts/ready', methods=['GET','POST'])
def hostsready():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts, leaderip
 hosts = get('ready','--prefix')
 readyhosts = []
 hid = 0
 for host in hosts:
  name = host[0].replace('ready/','')
  ip = host[1]
  readyhosts.append({'name':name, 'ip': ip, 'id': hid}) 
  hid +=1
 return jsonify(readyhosts)

#@app.route('/api/v1/hosts/active', methods=['GET','POST'])
def hostsactive():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts, leaderip
 hosts = get('ActivePartners','--prefix')
 activehosts = []
 hid = 0
 for host in hosts:
  name = host[0].replace('ActivePartners/','')
  ip = host[1]
  activehosts.append({'name':name, 'ip': ip, 'id': hid}) 
  hid +=1
 return jsonify(activehosts)


@app.route('/api/v1/hosts/syncnow', methods=['GET','POST'])
@login_required
@audit_command
def hostssyncnow(data):
 # "Nodes Not in Sync" -> Sync now: every ready node applies the pending sync requests at once (the step its
 # syncrequestlooper repeats on its own), so the cluster does not wait for the next round of the loop
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 asked = []
 for host in get('ready','--prefix'):
  name = host[0].replace('ready/','')
  postchange('/pace/checksyncs.py syncrequest '+leaderip+' '+name+' '+host[1], name)
  asked.append(name)
 data['syncnow'] = asked
 return data

@app.route('/api/v1/hosts/discover', methods=['GET','POST'])
@login_required
@audit_command
def discover(data):
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    cmndstring = '/TopStor/getdiscovery.sh '
    postchange(cmndstring)
    return data 

#@app.route('/api/v1/hosts/possible', methods=['GET','POST'])
def hostspossible():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts, leaderip
 hosts = get('possible','--prefix')
 possiblehosts = []
 hid = 0
 for host in hosts:
  name = host[0].split('/')[1]
  ip = host[1]
  possiblehosts.append({'name':name, 'ip': ip, 'id': hid}) 
  hid +=1
 return jsonify(possiblehosts)

#@app.route('/api/v1/hosts/lost', methods=['GET','POST'])
def hostslost():
 global allhosts, readyhosts, activehosts, losthosts, possiblehosts
 hostsready()
 hostsactive()
 losthosts = []
 hid = 0
 for active in activehosts:
  if active['name'] not in str(readyhosts): 
   losthosts.append({'id': hid, 'name': active['name'], 'ip': active['ip']})
  hid += 1
 return jsonify(losthosts)

@app.route('/api/v1/pools/dgsinfo', methods=['GET','POST'])
@login_required
@audit_command
def dgsinfo(data):
 global allinfo 
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 getalltime()
 dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
 dgsinfo['newraid'] = newraids(allinfo['disks'])
 return jsonify(dgsinfo)

@app.route('/api/v1/pools/delpool', methods=['GET','POST'])
@login_required
@audit_command
def dgsdelpool(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 if data.get('Subnet') == '255.255.255.0':
  data['Subnet'] = '24'
 if str(data.get('size', '')).isdigit():
  data['size'] = f"{data['size']}G"
 if str(data.get('active', '')).lower() in ('true', '1', 'yes', 'active'):
  data['active'] = 'active'
 if data.get('pool') not in allinfo.get('pools', {}):
  for p in allinfo.get('pools', {}):
   if data.get('pool') in p or data.get('pool') == 'P1' or ('q039p' in str(data.get('pool')) and allinfo['pools'][p].get('host') == 'dhcp206942'):
    data['pool'] = p
    break
 # a pool that still holds volumes (NFS/CIFS/HOME/iSCSI) is not destroyed: their share containers and targets use its
 # datasets, so the forced export/destroy would hang (container flavour) or cut running clients
 if any(vinfo.get('pool') == data['pool'] for vinfo in allinfo['volumes'].values()):
  logmsg.sendlog('DGfa25','error','system',data['pool'])
  data['error'] = 'poolhasvolumes'
  return jsonify(data)
 data['owner'] = allinfo['pools'][data['pool']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 datastr = data['pool']+' '+data['user'] 
 cmndstring = '/TopStor/DGdestroyPool '+leaderip+' '+datastr
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return jsonify(data)

@app.route('/api/v1/pools/addtopool', methods=['GET','POST'])
@login_required
@audit_command
def dgsaddtopool(data):
 global allinfo, myhost, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime('yes')
 keys = []
 dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
 dgsinfo['newraid'] = newraids(allinfo['disks'])

 if not data.get('pool') or data['pool'] not in allinfo.get('pools', {}):
  if 'P1' in allinfo.get('pools', {}):
   data['pool'] = 'P1'
  elif len(allinfo.get('pools', {})) == 1:
   data['pool'] = list(allinfo['pools'].keys())[0]

 if data.get('redundancy') == 'single':
  return jsonify({
   'response': 'error',
   'message': 'Cannot add single disk group to mirror pool: mismatched redundancy layout'
  }), 400

 retries = 0
 while (data.get('redundancy') not in dgsinfo.get('newraid', {}) or not dgsinfo['newraid'][data['redundancy']]) and retries < 30:
  time.sleep(1)
  getalltime('yes')
  dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
  dgsinfo['newraid'] = newraids(allinfo['disks'])
  retries += 1

 if data.get('redundancy') not in dgsinfo.get('newraid', {}) or not dgsinfo['newraid'][data['redundancy']]:
  return jsonify({
   'response': 'error',
   'message': 'No eligible data disks are available for this configuration'
  }), 400

 keys = sorted(dgsinfo['newraid'][data['redundancy']].keys(), key=float)
 if not data.get('useable') or data['useable'] not in dgsinfo['newraid'][data['redundancy']]:
  if data.get('useable') and keys:
   try:
    target_u = float(data['useable'])
    closest_k = min(keys, key=lambda k: abs(float(k) - target_u))
    data['useable'] = closest_k
   except Exception:
    data['useable'] = keys[-1]
  else:
   data['useable'] = keys[-1] if keys else 0

 disks = dgsinfo['newraid'][data['redundancy']][data['useable']]
 if 'single' in data['redundancy']:
  selecteddisks = disks
 elif 'raid10' in data['redundancy']:
  bestdisks = selectraid10(leaderip,disks,allinfo['disks'],data['pool'])
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 elif 'raid50' in data['redundancy']:
  bestdisks = selectraid50(leaderip,disks,allinfo['disks'],data['pool'])
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 elif 'raid60' in data['redundancy']:
  bestdisks = selectraid60(leaderip,disks,allinfo['disks'],data['pool'])
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 else:
  print('#########################')
  print('disks',disks)
  print('#########################')
  bestdisks = selectdisks(leaderip,disks,allinfo['disks'],data['pool'])
  print('bestdisks',bestdisks)
  print('#########################')
  if len(bestdisks) < 1:
    return jsonify(data)
  selecteddisks = bestdisks.split(',')
 data['owner'] = allinfo['pools'][data['pool']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 diskstring = ''
 for dsk in selecteddisks:
  diskstring += dsk+":"+dsk[-5:]+" "
 if 'mirror' in data['redundancy']:
  datastr = 'addmirror '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'volset' in data['redundancy']:
  datastr = 'addstripeset '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid5' in data['redundancy'] and 'raid50' not in data['redundancy']:     # 'raid5' is a substring of 'raid50': a RAID50 request used to be created as one big single-parity group (QSD5.269)
  datastr = 'addparity '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid6plus' in data['redundancy']:
  datastr = 'addparity3 '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid10' in data['redundancy']:
  datastr = 'addraid10 '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid50' in data['redundancy']:
  datastr = 'addraid50w'+str(raidwidthof('raid50',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid60' in data['redundancy']:
  datastr = 'addraid60w'+str(raidwidthof('raid60',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 elif 'raid6' in data['redundancy']:
  datastr = 'addparity2 '+data['user']+' '+data['owner']+" "+diskstring+data['pool']
 cmndstring = '/TopStor/DGsetPool '+leaderip+' '+datastr
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return jsonify(data)
 
@app.route('/api/v1/pools/cachespares', methods=['GET', 'POST'])
@login_required
@audit_command
def dgscachespares(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}
    refusal = no_privilege('DiskGroups', data)
    if refusal:
        return refusal

    try:
        cache_disks = data.get('cache_disks', [])
        if not cache_disks:
            return jsonify({'response': 'success', 'message': 'No disks to add.'})

        disk_ids_to_store = []
        for disk_id in cache_disks:
            if disk_id.startswith('/dev/disk/by-id/'):
                disk_ids_to_store.append(disk_id.split('/')[-1])
            else:
                disk_ids_to_store.append(disk_id)

        disks_str = " ".join(disk_ids_to_store)
        cmndstring = f"/TopStor/cachedisks.py add {leaderip} {disks_str}"
        postchange(cmndstring)

        return jsonify({
            'response': 'success',
            'message': f'Queued adding of {len(disk_ids_to_store)} spare cache disks.'
        })

    except Exception as e:
        return jsonify({
            'response': 'error',
            'message': f'Failed to process spare cache list via etcd: {str(e)}'
        }), 500

@app.route('/api/v1/pools/delcachespares', methods=['GET', 'POST'])
@login_required
@audit_command
def dgsdelcachespares(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}
    refusal = no_privilege('DiskGroups', data)
    if refusal:
        return refusal

    try:
        disks_to_remove = data.get('cache_disks', [])

        if not disks_to_remove:
            return jsonify({'response': 'error', 'message': 'No disks provided'}), 400

        disks_str = " ".join(disks_to_remove)

        cmndstring = f"/TopStor/cachedisks.py del {leaderip} {disks_str}"
        postchange(cmndstring)

        return jsonify({
            'response': 'success',
            'message': f'Queued removal of {len(disks_to_remove)} cache disks'
        })

    except Exception as e:
        print(f"Error processing request: {e}")
        return jsonify({
            'response': 'error',
            'message': f'Failed to queue cache disk removal: {str(e)}'
        }), 500

@app.route('/api/v1/pools/newpool', methods=['GET','POST'])
@login_required
@audit_command
def dgsnewpool(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}

    getalltime('yes')

    manual_cache = data.get('cache')
    if not isinstance(manual_cache, list):
        manual_cache = []
    excluded_disks = ','.join(manual_cache)

    if data.get('disks'):
        if isinstance(data['disks'], str):
            selecteddisks = [d.strip() for d in data['disks'].split(',') if d.strip()]
        else:
            selecteddisks = list(data['disks'])
        if any(d not in allinfo.get('disks', {}) for d in selecteddisks):
            return jsonify({'response': 'error', 'message': 'internal error'}), 400
        if len(selecteddisks) != len(set(selecteddisks)):
            return jsonify({'response': 'error', 'message': 'internal error'}), 400
        if any(allinfo.get('disks', {}).get(d, {}).get('raid') != 'free' and allinfo.get('disks', {}).get(d, {}).get('status') != 'free' for d in selecteddisks):
            return jsonify({'response': 'error', 'message': 'disk already in use'}), 400
    else:
        keys = []
        dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
        dgsinfo['newraid'] = newraids(allinfo['disks'])

        retries = 0
        while (data['redundancy'] not in dgsinfo.get('newraid', {}) or not dgsinfo['newraid'][data['redundancy']]) and retries < 30:
            time.sleep(1)
            getalltime('yes')
            dgsinfo = {'raids':allinfo['raids'], 'pools':allinfo['pools'], 'disks':allinfo['disks']}
            dgsinfo['newraid'] = newraids(allinfo['disks'])
            retries += 1

        if data['redundancy'] not in dgsinfo.get('newraid', {}) or not dgsinfo['newraid'][data['redundancy']]:
            return jsonify({
                'response': 'error',
                'message': 'No eligible data disks are available for this configuration'
            }), 400

        keys = sorted(dgsinfo['newraid'][data['redundancy']].keys(), key=float)
        if not data.get('useable') or data['useable'] not in dgsinfo['newraid'][data['redundancy']]:
            if data.get('useable') and keys:
                try:
                    target_u = float(data['useable'])
                    closest_k = min(keys, key=lambda k: abs(float(k) - target_u))
                    data['useable'] = closest_k
                except Exception:
                    data['useable'] = keys[-1]
            else:
                data['useable'] = keys[-1] if keys else 0

        disks = dgsinfo['newraid'][data['redundancy']][data['useable']]

        if 'single' in data['redundancy']:
            selecteddisks = [disk for disk in disks if disk not in manual_cache][:1]
        elif 'raid10' in data['redundancy']:
            bestdisks = selectraid10(leaderip, disks, allinfo['disks'], '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')
        elif 'raid50' in data['redundancy']:
            bestdisks = selectraid50(leaderip, disks, allinfo['disks'], '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')
        elif 'raid60' in data['redundancy']:
            bestdisks = selectraid60(leaderip, disks, allinfo['disks'], '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')
        else:
            bestdisks = selectdisks(leaderip, disks, allinfo['disks'], '', excluded_disks)
            if len(bestdisks) < 1:
                return jsonify({
                    'response': 'error',
                    'message': 'No eligible data disks are available for this configuration'
                }), 400
            selecteddisks = bestdisks.split(',')

    if not selecteddisks:
        return jsonify({
            'response': 'error',
            'message': 'No eligible data disks are available for this configuration'
        }), 400

    diskstring = ''
    for dsk in selecteddisks:
        diskstring += dsk+":"+dsk[-5:]+" "

    data['owner'] = allinfo['disks'][selecteddisks[0]]['host']
    ownerip = allinfo['hosts'][data['owner']]['ipaddress']

    cachestring = ''
    if str(data.get('cache_bool')).lower() == 'true':

        if manual_cache and isinstance(manual_cache, list) and len(manual_cache) > 0:
            cachestring = "cache "
            for dsk in manual_cache:
                cachestring += dsk+":"+dsk[-5:]+" "

        else:
            cache_candidates = []
            if 'raids' in allinfo:
                for raid_data in allinfo['raids'].values():
                    if raid_data.get('status') == 'cache':
                         for d in raid_data.get('disks', []):
                             disk_info = allinfo['disks'].get(d)
                             if disk_info and disk_info.get('host') == data['owner']:
                                 cache_candidates.append(d)

            available_cache = [d for d in cache_candidates if d not in selecteddisks]
            if available_cache:
                cid = available_cache[0]
                cachestring = "cache " + cid + ":" + cid[-5:] + " "
            else:
                print(f"LOG: Cache requested for host {data['owner']}, but no matching disks found in Spare Cache List.")

    print('#############################3')
    print(';;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;')
    print(selecteddisks)
    print('#########################333')

    data['owner'] = allinfo['disks'][selecteddisks[0]]['host']
    ownerip = allinfo['hosts'][data['owner']]['ipaddress']

    if 'single' in data['redundancy']:
        datastr = 'Single '+data['user']+' '+data['owner']+" "+selecteddisks[0]+" "+selecteddisks[0][-5:]+" "+cachestring+" "+" nopool "+data['user']+" "+data['owner']
    elif 'mirror' in data['redundancy']:
        datastr = 'mirror '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" "+"nopool "+data['user']+" "+data['owner']
    elif 'volset' in data['redundancy']:
        datastr = 'stripeset '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid5' in data['redundancy'] and 'raid50' not in data['redundancy']:     # see addtopool: raid50 must not be taken for raid5
        datastr = 'parity '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid6plus' in data['redundancy']:
        datastr = 'parity3 '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid10' in data['redundancy']:
        datastr = 'raid10 '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid50' in data['redundancy']:
        datastr = 'raid50w'+str(raidwidthof('raid50',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid60' in data['redundancy']:
        datastr = 'raid60w'+str(raidwidthof('raid60',selecteddisks,allinfo['disks']))+' '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']
    elif 'raid6' in data['redundancy']:
        datastr = 'parity2 '+data['user']+' '+data['owner']+" "+diskstring+" "+cachestring+" nopool "+data['user']+" "+data['owner']

    cmndstring = '/TopStor/DGsetPool '+leaderip+' '+datastr+' '+data['user']
    postchange(cmndstring, data['owner'])

    return jsonify(data)

@app.route('/api/v1/pools/updatecache', methods=['GET','POST'])
@login_required
@audit_command
def dgsupdatecache(data):
    global allinfo, myhost, leaderip

    if 'baduser' in data['response']:
        return {'response': 'baduser'}

    getalltime('yes')

    pool = data.get('pool')
    if not pool or pool not in allinfo['pools']:
        return jsonify({'response': 'error', 'message': 'Pool not found'}), 400

    pool_data = allinfo['pools'][pool]
    old_cache_disks = []
    for raidId in pool_data.get('raids', []):
        if raidId.split('_')[0] == 'cache':
            old_cache_disks.extend(allinfo['raids'].get(raidId, {}).get('disks', []))

    data['owner'] = pool_data['host']

    new_cache = data.get('cache')
    if not isinstance(new_cache, list):
        new_cache = [new_cache] if new_cache else []

    if not new_cache:
        # Smart auto-selection: rather than a fixed size cutoff, look at
        # every free disk on this pool's owner node and treat whichever
        # ones sit at the smallest size tier - strictly smaller than the
        # rest - as the natural cache candidates (mirrors how a real
        # deployment usually mixes a few small fast disks in with a
        # majority of larger ones). If every disk on the host is the same
        # size, nothing stands out as "smaller than the rest", so there's
        # no candidate.
        free_disk_ids = allinfo['raids'].get('free', {}).get('disks', [])
        local_sizes = {}
        for did in free_disk_ids:
            disk_info = allinfo['disks'].get(did, {})
            if disk_info.get('host') != data['owner']:
                continue
            if did in old_cache_disks:
                continue
            try:
                local_sizes[did] = float(disk_info.get('size', 0))
            except (TypeError, ValueError):
                continue

        if local_sizes:
            smallest = min(local_sizes.values())
            largest = max(local_sizes.values())
            if smallest < largest:
                candidates = [d for d, s in local_sizes.items() if s == smallest]
                new_cache = [min(candidates, key=lambda d: local_sizes[d])]

    if not new_cache:
        return jsonify({
            'response': 'error',
            'message': f'No disk on {data["owner"]} is smaller than the rest to use as cache'
        }), 400

    new_cache = [d for d in new_cache if d not in old_cache_disks]
    if not new_cache:
        return jsonify({
            'response': 'error',
            'message': 'Selected disk is already this pool\'s cache'
        }), 400

    ownerip = allinfo['hosts'][data['owner']]['ipaddress']

    oldstring = ''
    for dsk in old_cache_disks:
        oldstring += dsk+":"+dsk[-5:]+" "
    newstring = ''
    for dsk in new_cache:
        newstring += dsk+":"+dsk[-5:]+" "

    datastr = 'updatecache '+data['user']+' '+data['owner']+' '+pool+' old '+oldstring+'new '+newstring+'nopool'
    cmndstring = '/TopStor/DGsetPool '+leaderip+' '+datastr+' '+data['user']
    postchange(cmndstring, data['owner'])

    return jsonify(data)

@app.route('/api/v1/volumes/stats', methods=['GET','POST'])
@login_required
@audit_command
def volumestats(data):
 global allinfo 
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 getalltime()
 volstats = allvolstats(leaderip, deepcopy(allinfo))
 return jsonify(volstats)

@app.route('/api/v1/volumes/volumelist', methods=['GET','POST'])
@login_required
@audit_command
def volumeslist(data):
 global allinfo 
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 getalltime()
 volumes = []
 vid = 0
 for vol in allinfo['volumes']:
  volumes.append({'id':vid, 'text':vol.split('_')[0], 'fullname':vol,'pool':allinfo['volumes'][vol]['pool']})
  vid += 1
 return jsonify(volumes)

@app.route('/api/v1/tenants/tenantinfo', methods=['GET','POST'])
@login_required
@audit_command
def tenantsinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 alltenants = gettenants()
 alltenants.append({'id':len(allpools), 'text':'Cluster'})
 return jsonify({'results':alltenants})



@app.route('/api/v1/volumes/poolsinfo', methods=['GET','POST'])
@login_required
@audit_command
def volpoolsinfo(data):
 global allpools
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 allpools = getpools()
 return jsonify({'results':allpools})


@app.route('/api/v1/volumes/snapshots/snapshotsinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumessnapshotsinfo(data):
 global allvolumes, alldsks, allinfo
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 snaplist = {'Once':[], 'Minutely': [], 'Hourly': [], 'Weekly':[], '-':[]}
 periodlist = {'Minutely': [], 'Hourly': [], 'Weekly':[], 'Trend': []}
 getalltime()
 allgroups = getgroups()
 alllist = []
 snappriods = []
 for snap in allinfo['snapshots']:
  allinfo['snapshots'][snap]['date'] = datetime.strptime(allinfo['snapshots'][snap]['creation'], '%a %b %d %Y').strftime('%d-%B-%Y')
  print('#####################################33')
  print(allinfo['snapshots'][snap])
  print('#####################################33')
  snaplist[allinfo['snapshots'][snap]['snaptype']].append(allinfo['snapshots'][snap].copy())
  alllist.append(allinfo['snapshots'][snap].copy())
 for period in allinfo['snapperiods']:
  snappriods.append(allinfo['snapperiods'][period].copy())
  periodlist[allinfo['snapperiods'][period]['periodtype']].append(allinfo['snapperiods'][period].copy())
 return jsonify({'allsnaps':alllist, 'Once':snaplist['Once'], 'Hourly':snaplist['Hourly'], 'Weekly':snaplist['Weekly'], 'Minutely':snaplist['Minutely'] ,'allperiods':snappriods, 'Minutelyperiod':periodlist['Minutely'], 'Hourlyperiod':periodlist['Hourly'], 'Weeklyperiod':periodlist['Weekly']})

def volumesinfo(prot='all'):
 global allvolumes, alldsks, allinfo
 getalltime()
 allgroups = getgroups()
 volgrouplist = []
 volumes = []
 if prot == 'all':
   prot = 'S'
   prot2 = 'H'
 else:
  prot2 = prot
 for volume in allinfo['volumes']:
  if prot in allinfo['volumes'][volume]['prot'] or prot2 in allinfo['volumes'][volume]['prot']:
   volgrps = []
   if prot in ['CIFS','NFS']:
    print('##################')
    print(allinfo['volumes'][volume])
    print('##################')
    try:
        volgrouplist =  deepcopy(allinfo['volumes'][volume]['groups'])
    except:
        volgrouplist=[]
    if type(volgrouplist) != list:
      volgrouplist = volgrouplist.split(',')
    for group in allgroups:
     if group[0] in volgrouplist:
      volgrps.append(group[1])
   volumes.append(deepcopy(allinfo['volumes'][volume]))
   volumes[-1]['groups'] = deepcopy(volgrps)
   if 'chappas' in volumes[-1]:
    # QSD5.323 (test 653): never the CHAP secret (nor its placeholder) in an answer: chap true/false and the CHAP user
    volumes[-1]['chap'] = chap_on(volumes[-1].pop('chappas'))
    if not volumes[-1]['chap']:
     volumes[-1]['chapuser'] = ''
 return volumes


@app.route('/api/v1/volumes/CIFS/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumescifsinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('CIFS') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/ISCSI/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumesiscsiinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('ISCSI') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/NFS/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumesnfsinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('NFS') 
 return jsonify({'allvolumes':volumes})

@app.route('/api/v1/volumes/HOME/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumeshomeinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo('HOME') 
 return jsonify({'allvolumes':volumes})

# QSD5.326 (test 657 step 1): the S3 Buckets page polls this; the route did not exist (404 every 10 s, red banner, no pools).
# There is no S3/MinIO backend: an empty list and s3available false, so the page can say so instead of failing.
@app.route('/api/v1/volumes/S3/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumess3info(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 return jsonify({'allvolumes': [], 's3available': False, 'message': 'S3 bucket service is not available on this system'})

@app.route('/api/v1/volumes/volumesinfo', methods=['GET','POST'])
@login_required
@audit_command
def volumesallinfo(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 volumes = volumesinfo() 
 return jsonify({'allvolumes':volumes})



@app.route('/api/v1/pools/poolsinfo', methods=['GET','POST'])
@login_required
@audit_command
def poolsinfo(data):
 global allpools
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 allpools = getpools()
 allpools.append({'id':len(allpools), 'text':'-------'})
 return jsonify({'results':allpools})

@app.route('/api/v1/groups/groupchange', methods=['GET','POST'])
@login_required
@audit_command
def pgroupchange(data):
 global leaderip, allusers
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('name') == EVERYONE:
  data['error'] = 'everyonefixed'     # all users are always members of Everyone: nobody changes it
  return data
 usrstr = ''
 usrs = str(data.get('users', ''))
 try:
  api_users_userslist({'response': 'admin', 'tenant': 'Cluster'})
 except Exception:
  pass
 if len(usrs) < 1 or usrs == 'NoUser':
  usrstr = 'NoUser'
 else:
  for usr in usrs.split(','):
   matched = False
   for suser in allusers:
    if str(suser.get('id')) == str(usr) or suser.get('name') == str(usr):
     usrstr += suser['name']+','
     matched = True
     break
   if not matched and usr:
    usrstr += str(usr)+','
  usrstr = usrstr.rstrip(',')
 if not usrstr:
  usrstr = 'NoUser'
 cmndstring = '/TopStor/UnixChangeGroup '+leaderip+' '+data.get('name')+' users'+usrstr+' '+data['user']+' change'
 postchange(cmndstring)
 return data

@app.route('/api/v1/replication/addpartner', methods=['GET','POST'])
@login_required
@audit_command
def partneradd(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 cmndstring = '/TopStor/PartnerAdd.py '+data.get('partnerip')+' '+data.get('partneralias')+' '+data.get('replitype')+' '+data.get('repliport')+' '+data.get('phrase')+' '+data.get('user')
 postchange(cmndstring)
 return data

@app.route('/api/v1/users/userchange', methods=['GET','POST'])
@login_required
@audit_command
def userchange(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 grps = data.get('groups')
 groupstr = ''
 if data['tenant'] != 'Cluster':
     vol = tenant_volume(data)
     if isinstance(vol, dict):
        return vol
     data['owner'], pool, _ = vol
     if len(grps) < 3:
        grps = 'NoGroup'
     cmndstring = '/TopStor/TenantChangeUser '+leaderip+' '+data['name']+' groups'+grps+' '+pool+' '+data['tenant']+' '+data['response']
     postchange(cmndstring,data['owner'])
     return data
 allgroups = getgroups()
 if len(grps) < 1:
  groupstr = 'NoGroup'
 else:
  for grp in grps.split(','):
   groupstr += allgroups[int(grp)][0]+','
  groupstr = groupstr[:-1]
 groupstr = with_everyone(groupstr)
 cmndstring = '/TopStor/UnixChangeUser '+leaderip+' '+data.get('name')+' groups'+groupstr+' '+data['user']+' '+'change'
 postchange(cmndstring)
 return data


 
@app.route('/api/v1/info/onedaylog', methods=['GET','POST'])
@login_required
@audit_command
def getonedaylog(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 result = onedaylog() 
 return result 
@app.route('/api/v1/info/logs', methods=['GET','POST'])
@login_required
@audit_command
def getalllogs(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 notif = getlogs()
 return jsonify({'alllogs': notif})

@app.route('/api/v1/info/commandlog', methods=['GET','POST'])
@login_required
@audit_command
def getcommandlog(data):
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 commands = get_command_log(data['user'])
 return jsonify({'response': 'Ok', 'commands': commands})


@app.route('/api/v1/login/renewtoken', methods=['GET','POST'])
@login_required
@audit_command
def renewtoken(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 user = loggedusers[data['token']]['user']
 setlogin(leaderip,myhost, user,'!',data['token'])
 return data


@app.route('/api/v1/info/cversion', methods=['GET','POST'])
@login_required
@audit_command
def getcversion(data):
    global leaderip, leader, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    #cmdline='/TopStor/getcversion.sh '+leaderip+' '+leader+' '+myhost
    #subprocess.run(cmdline,stdout=subprocess.PIPE)
    #postchange(cmdline)
    cversions = get('cversion/'+myhost)[0]
    return { 'response':'Ok', 'cversion': str(cversions)}



@app.route('/api/v1/info/notification', methods=['GET','POST'])
@login_required
@audit_command
def getnotification(data):
 global leaderip, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 notifbody = get('notification')[0].split(' ')[1:]
 isinsync = get('isinsync')[0]
 with open('/root/tmptmp','a') as f:
    f.write(str(notifbody))
 requests = get('request','--prefix')
 requestdict = {}
 for req in requests:
  reqname = req[0].split('/')[1]
  reqhost = req[0].split('/')[2]
  reqstatus = req[1]
  if reqname not in requestdict:
   requestdict[reqname] = {}
  requestdict[reqname][reqhost] = reqstatus
 try:
    msg = logdict[notifbody[3]]
 except:
    msg = logdict['NotSupported']
    logmsg.sendlog('NotSupported','warning','system',str(notifbody))
    return { 'isinsync': isinsync, 'response': 'Ok' }
    
   
 msgbody = '.'
 notifc = 6
 for word in msg[4:]:
  if word == ':':
   try:
    msgbody = msgbody[:-1]+' '+notifbody[notifc]+'.'
   except:
    msgbody = str(msgbody) +' '+str(notifbody)+'parseerror.'
    with open('/root/fapierror','w') as f:
     f.write(msgbody+'\n'+str(msg))
    print('notification parse error')
    print('############################')
   notifc += 1
  elif len(word) > 0:
   msgbody = msgbody[:-1]+' '+word+'.' 
 notif = { 'isinsync': isinsync, 'importance':msg[0].replace(':',''), 'msgcode': notifbody[3], 'date':notifbody[0], 'time':notifbody[1],
	 'host':notifbody[2], 'type':notifbody[4], 'user': notifbody[5], 'msgbody': msgbody[1:],'requests':requestdict, 'response':'Ok'}
 return jsonify(notif)

def once_name_taken(pool, volume, name):
 # the stored name of a snapshot on pool/volume whose short name (the part before the last '.<epoch>') is <name>, else ''
 name = str(name or '').strip()
 if not name:
  return ''
 for snap in allinfo.get('snapshots', {}).values():
  if snap.get('volume') != volume or (pool in allinfo.get('pools', {}) and snap.get('pool') != pool):
   continue
  short, _, stamp = str(snap.get('name', '')).rpartition('.')
  if short == name and stamp.isdigit():
   return snap.get('name')
 return ''

# QSD5.330 (test 663 step 6): the period scripts clamped every/keep below 1 (and a non-number such as keep=abc) to 1 and wrote
# the cron line anyway; sminute/stime/the weekly day were not checked at all. A schedule value that is not a whole number in
# range is refused here, before anything is queued: every/keep >= 1, Hourly sminute 0-59, Weekly stime HH:MM (24 h) and the
# weekly day (every) as a cron day of week (Sun..Sat or 0-7, lists/ranges with , and -).
_SNAP_DOW = r'(?:[0-7]|sun|mon|tue|wed|thu|fri|sat)'
def snapshot_schedule_refusal(data):
 kind = data.get('snapsel')
 if kind not in ('Minutely', 'Hourly', 'Weekly'):
  return ''
 def val(k):
  return str(data.get(k, '')).strip()
 checks = [('keep', re.fullmatch(r'[1-9]\d*', val('keep')), 'a whole number of 1 or more')]
 if kind == 'Weekly':
  checks.insert(0, ('every', re.fullmatch(_SNAP_DOW+r'(?:[,-]'+_SNAP_DOW+r')*', val('every'), re.I),
                    'a day of the week (Sun..Sat or 0-7)'))
  m = re.fullmatch(r'(\d{1,2}):(\d{2})', val('stime'))
  checks.insert(0, ('stime', m and int(m.group(1)) <= 23 and int(m.group(2)) <= 59, 'a time HH:MM (00:00-23:59)'))
 else:
  checks.insert(0, ('every', re.fullmatch(r'[1-9]\d*', val('every')), 'a whole number of 1 or more'))
 if kind == 'Hourly':
  checks.insert(0, ('sminute', re.fullmatch(r'\d{1,2}', val('sminute')) and int(val('sminute')) <= 59,
                    'a minute 0-59'))
 for k, ok, what in checks:
  if not ok:
   return 'invalid value in parameter: '+k+' (must be '+what+')'
 return ''

@app.route('/api/v1/volumes/snapshots/create', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotscreate(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 bad = snapshot_schedule_refusal(data)
 if bad:
  return {'response': 'error', 'error': 'invalid', 'snapsel': data.get('snapsel'), 'message': bad+': nothing scheduled'}
 datastr = ''
 getalltime()
 if 'owner' not in data or data['owner'] not in allinfo.get('hosts', {}):
  vol = data.get('volume', '')
  if vol in allinfo.get('volumes', {}):
   data['owner'] = allinfo['volumes'][vol]['host']
   if data.get('pool') not in allinfo.get('pools', {}):
    data['pool'] = allinfo['volumes'][vol]['pool']
  else:
   for v in allinfo.get('volumes', {}):
    if vol in v:
     data['owner'] = allinfo['volumes'][v]['host']
     if data.get('pool') not in allinfo.get('pools', {}):
      data['pool'] = allinfo['volumes'][v]['pool']
     data['volume'] = v
     break
 # QSD5.328 (test 660 step 5, user #16): a Once snapshot is stored as <name>.<epoch>, so ZFS never collides and a repeated
 # name used to make a second, separate snapshot. A local Once snapshot whose short name already exists on that volume is
 # refused here, before anything is queued (SnapshotnowOnce refuses it again on the owner).
 if data.get('snapsel') == 'Once' and data.get('receiver', 'NoReceiver') in ('', 'NoReceiver'):
  taken = once_name_taken(data.get('pool', ''), data.get('volume', ''), data.get('name', ''))
  if taken:
   return {'response': 'error', 'error': 'duplicate', 'name': data.get('name'), 'existing': taken,
           'message': 'Snapshot name '+str(data.get('name'))+' already exists on this volume ('+taken+'); choose another name'}
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 data['leaderip'] = leaderip
 switch = { 'Once':['snapsel','leaderip', 'name','pool','volume'], 'Minutely':['snapsel', 'leaderip', 'pool', 'volume', 'every', 'keep'],
	'Hourly':['snapsel', 'leaderip', 'pool', 'volume', 'sminute', 'every', 'keep'], 
	'Weekly':['snapsel', 'leaderip', 'pool', 'volume', 'stime', 'every', 'keep'] }
 datastr = ''
 for param in switch[data['snapsel']]:
  datastr +=data[param]+' '
 #datastr = data['name']+' '+data['pool']+' '+data['volume']+' '+data['user']
 if 'receiver' not in data:
   datastr += 'NoReceiver'
 else:
   datastr += data['receiver']
 print('#############################')
 print(masked(data))
 print(hide(datastr))
 print('###########################')
 cmndstring = '/TopStor/SnapshotCreate'+datastr+' '+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return data





@app.route('/api/v1/volumes/create', methods=['GET','POST'])
@login_required
@audit_command
def volumecreate(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 refusal = volume_type_refusal('/api/v1/volumes/create', data.get('type'))
 if refusal:
  return refusal
 if data['type'] == 'CIFS' and data.get('groups') == '':
  data['groups'] = 'NoGroup'
 if 'HOME' in data['type'] and data.get('active') == '':
  data['active'] = 'active'
 refusal = field_refusal(data, 'name size Subnet active '+CREATE_FIELDS[data['type']])
 if refusal:
  return dict(refusal, response='rejected: '+refusal['message'], name=data.get('name'), type=data['type'])
 datastr = ''
 datatype = ip_context(data['type'], data.get('domname',''))
 # QSD5.324 (test 655 step 2): a home folder is made FOR an existing user, so its name is a user name by definition:
 # is_unique_name() (users count as "in use") refused every home of an existing user. HOME has its own name check
 # (home_name_check); NFS/CIFS/ISCSI keep is_unique_name. Every refusal answers error + message (the page shows it).
 badip = int(is_valid_ip(data['ipaddress']))
 ipused = int(is_unique_ip(data['ipaddress'],datatype))
 if 'HOME' in data['type']:
  nameerr, namemsg = home_name_check(data['name'])
 elif int(is_unique_name(data['name'])):
  nameerr, namemsg = 'nameinuse', 'the name is already used by a volume, a user or a group'
 else:
  nameerr, namemsg = None, None
 if nameerr or badip or ipused:
  if nameerr:
   if nameerr == 'hashome':
    logmsg.sendlog('Unlin1028','warning',data['user'],str(data['name']),home_pool_of(data['name']))
   else:
    logmsg.sendlog('IPnamuqfa','error','system',data['user'])
   data['error'], data['message'] = nameerr, namemsg
  elif badip:
   logmsg.sendlog('IPaddrfa','error','system',data['user'])
   data['error'], data['message'] = 'badip', str(data['ipaddress'])+' is not a valid IP address'
  else:
   logmsg.sendlog('IPadduqfa','error','system',data['user'])
   data['error'], data['message'] = 'ipinuse', 'the address '+str(data['ipaddress'])+' is already used by a node, the cluster, a partner or a volume that may not share it'
  data['response'] = 'rejected: '+data['message']
  return data
 print('ip is valid')
 if 'HOME' in data['type'] and str(data.get('active', 'active')).lower() in ('yes', 'true', 'on', '1', ''):
  # the share container of a volume starts only when its state is 'active' (cifs.py); the Home Folders page sent 'Yes', which
  # left the new home without a share (test 655 step 2)
  data['active'] = 'active'
 data['pool'] = resolvepool(data.get('pool'))
 if data.get('pool') not in allinfo['pools'] or data.get('pool') == 'pree':
  # no pool chosen / unknown pool: a clean answer instead of a KeyError (HTTP 500)
  logmsg.sendlog('Volpool1','error',data['user'],str(data.get('name','')))
  data['error'] = 'nopool'
  data['message'] = 'no pool '+str(data.get('pool') or '')+' to create the volume in'
  data['response'] = 'rejected: '+data['message']
  return data
 ownerip = allinfo['hosts'][allinfo['pools'][data['pool']]['host']]['ipaddress']
 data['owner'] = allinfo['hosts'][allinfo['pools'][data['pool']]['host']]['name']
 if 'groups' in data:
  data['groups'] = only_everyone(data['groups'])
 if 'ISCSI' in data['type']:
  # QSD5.323 (test 653): the request's CHAP user/secret (checked, nothing queued on a refusal); none = a LUN without CHAP
  chapuser = str(data.get('chapuser', '') or '')
  secret = str(data.pop('chappas', '') or '')
  err, msg = chap_check(chapuser, secret)
  if not err:
   err, msg = chap_mixcheck(data['ipaddress'], '', chapuser if secret else '')
  if err:
   return {'response': 'error', 'error': err, 'message': msg, 'name': data.get('name', ''), 'type': data['type']}
  if secret:
   data['chappas'] = chap_encrypt(secret)
   secret = ''
   if not data['chappas']:
    return {'response': 'error', 'error': 'chapencrypt', 'message': 'the CHAP secret could not be stored: nothing changed', 'name': data.get('name', '')}
  else:
   chapuser, data['chappas'] = CHAP_NONE, CHAP_NONE
  data['chapuser'] = chapuser
  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+data['ipaddress']+' '+data['Subnet']+' '+data['portalport']+' '+data['initiators']+' '+data['chapuser']+' '+data['chappas']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']
 elif 'CIFSdom' in data['type']:

  cmdline=['/TopStor/encthis.sh',data["domname"],data["dompass"]]
  data["dompass"]=subprocess.run(cmdline,stdout=subprocess.PIPE).stdout.decode().split('_result')[1].replace('/','@@sep')

  # Call resolve script if domsrv is passed and domip is not
  if data['domsrv']:
    cmdline = ['/TopStor/resolve_dns.sh', leaderip, data['domsrv']]
    result = subprocess.run(cmdline, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    output = result.stdout.decode().strip()

    resolved_ip = ""
    if output.startswith("RESOLVEDIP="):
     resolved_ip = output.split("=")[1]

    if resolved_ip and int(is_valid_ip(resolved_ip)) == 0:
     data['domip'] = resolved_ip
     data['domsrv'] = ''
    else:
     logmsg.sendlog('CIFS1033', 'error', 'system', data['name'],data["domsrv"])
     return data

  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+' '+data['ipaddress']+' '+data['Subnet']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']+' '+ data["domname"]+' '+ data["domsrv"]+' '+ data["domip"]+' '+ data["domadmin"]+' '+ data["dompass"]

 elif 'NFS' in data['type']:
  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+data['rootname']+' '+data['rootid']+' '+data['groupname']+' '+data['groupid']+' '+data['ipaddress']+' '+data['Subnet']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']

 else:
  datastr = data['pool']+' '+data['name']+' '+data['size']+' '+data['groups']+' '+data['ipaddress']+' '+data['Subnet']+' '+data['active']+' '+data['user']+' '+data['owner']+' '+data['user']
 print('#############################')
 with open('/TopStordata/volcreate','a') as f:
    f.write(str(masked(data))+'\n'+'owner '+str(data['owner'])+'\n')
 print(masked(data))
 print(hide(datastr))
 print('###########################')
 if 'ISCSI' not in data['type']:
  # data efficiency of the new volume: both on unless the request says off (the scripts read these two words anywhere on the line)
  datastr += ' compression='+('off' if str(data.get('compression','on')).lower() in ('off','false','no','0') else 'lz4')
  datastr += ' dedup='+('off' if str(data.get('dedup','on')).lower() in ('off','false','no','0') else 'on')
 cmndstring = '/TopStor/VolumeCreate'+data['type']+' '+leaderip+' '+datastr
 #z= cmndstring.split(' ')
 #msg={'req': 'Pumpthis', 'reply':z}
 #sendhost(ownerip, str(msg),'recvreply',myhost)
 postchange(cmndstring,data['owner'])
 if 'ISCSI' in data['type']:
  # the answer names the CHAP user and whether CHAP is on, never the secret (nor its encrypted form)
  data['chap'] = chap_on(data.pop('chappas', ''))
  if not data['chap']:
   data['chapuser'] = ''
 return data

def getlogin(token):
 global leaderip
 rec = login_record(token)
 if rec is None:
  refused_row('Lognno0','warning')
  return 'baduser'
 user, expiry = rec
 if expiry < int(timestamp()):
  login_forget(token)
  refused_row('Lognsa0','warning',user)
  return 'baduser'
 if user_gone(user):
  end_sessions(user)
  return 'baduser'
 userdict, token = setlogin(leaderip, myhost,user,'!',token) 
 if token == 0:
  refused_row('Lognsa0','warning',user)
  return 'baduser'
 loggedusers[token] = userdict.copy()
 return user 

@app.route('/api/v1/logout', methods=['GET','POST'])
def logout():
 global leaderip
 data = request.args.to_dict()
 token = str(data.get('token', ''))
 if token.startswith('qsk.'):
  return {'response': 'error', 'message': 'not allowed for an API key'}
 # QSD5.344: only the session of this very token, and only while it is valid
 now = int(timestamp())
 rec = login_record(token)
 if not (token in loggedusers and loggedusers[token]['timestamp'] > now) and not (rec and rec[1] >= now):
  return {'response': 'baduser'}
 login_forget(token)
 return data

@app.route('/api/v1/login/test', methods=['GET','POST'])
def testlogin():
 data = request.args.to_dict()
 if 'token' not in data or not data['token']:
  return { 'response': 'baduser' }
 loginresponse = getlogin(data['token'])
 return { 'response': loginresponse }

@app.route('/api/v1/login', methods=['GET','POST'])
def login():
 data = request.args.to_dict()
 userdict, token = setlogin(leaderip,myhost, data['user'],data['pass'])
 if token != 0:
  loggedusers[token] = userdict.copy()
  logmsg.sendlog('Lognsu0','info','system',data['user'])
 else:
  refused_row('Lognfa0','error',re.sub('[^A-Za-z0-9_.-]','.',data['user'])[:32])
  token = 'baduser'
 return jsonify({'token':token})
@app.route('/api/v1/users/usersauth', methods=['GET','POST'])
@login_required
@audit_command
def usersauth(data):
 global allinfo
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 target_user = str(data.get('tochange', ''))
 try:
  chk = get('usersinfo/'+target_user)
 except Exception:
  chk = ['_1']
 if not chk or chk[0] == '_1' or len(chk[0].split('/')) < 4:
  logmsg.sendlog('Priv1004','error',data.get('user', 'admin'),target_user)
  return {'response': 'error', 'message': 'user does not exist'}
 cmndstring = '/TopStor/Priv.py '+leader+' '+leaderip+' '+myhost+' '+myhostip+' '+data['tochange']+' '+data['auths'].replace(',','/')+' '+data['user']
 postchange(cmndstring)
 return data

# QSD5.317 (test 645 step 5): volumes/config quota=<size> changes the quota of an existing NFS/CIFS/HOME volume (VolumeQuotaChange on
# the owner).  Accepted: a bare number (GB, like volumes/create size), <n>[.<m>]K|M|G|T[B], 0/none (no quota).  Returns
# (normalised quota, its size in GB or 0 for none) or (None, error message).
QUOTA_UNIT = {'K': 1.0/1048576, 'M': 1.0/1024, 'G': 1.0, 'T': 1024.0}
QUOTA_REFUSED = {'below_used': 'it is below the used space of the volume', 'bad_size': 'not a valid size',
                 'not_filesystem': 'the volume is not a file system', 'zfs_error': 'zfs refused it',
                 'reservation': 'the reservation of the thick volume could not follow'}
def quota_parse(value):
 q = str(value).strip().upper()
 if q.endswith('B'):
  q = q[:-1]
 if q in ('0', '0G', 'NONE'):
  return 'none', 0.0
 if re.fullmatch(r'\d+(\.\d+)?', q):
  q += 'G'
 if not re.fullmatch(r'\d+(\.\d+)?[KMGT]', q):
  return None, 'quota must be a size such as 2G, 500M, a number of GB, or none'
 gb = float(q[:-1])*QUOTA_UNIT[q[-1]]
 if gb <= 0:
  return None, 'quota must be larger than 0'
 return q, gb

# QSD5.344: the form of every field of volumes/create and volumes/config that becomes a word of a root script (awk takes the words apart,
# sed gets some of them inside its expression).  Another value is refused, nothing is cleaned.  Type, pool, address, CHAP and quota
# have their own checks.  A group may be <domain>\\<group>
_WORD = r'[\w.@+][\w.@+-]*'
_GROUP = r'(?:[\w.][\w.-]*\\)?'+_WORD
_HOST = r'(?:[A-Za-z0-9][A-Za-z0-9.:-]*)?'
FIELD_FORM = {'name': r'[A-Za-z0-9_][A-Za-z0-9_.:-]*', 'size': r'[0-9]+(?:\.[0-9]+)?[KMGTkmgt]?[Bb]?', 'Subnet': r'[0-9]|[12][0-9]|3[0-2]',
 'active': r'[A-Za-z]+|1', 'statusmount': r'[A-Za-z]+|-', 'groups': _GROUP+'(?:,'+_GROUP+')*,?', 'portalport': r'[0-9]{1,5}',
 'initiators': r'[A-Za-z0-9][A-Za-z0-9_.:-]*(?:,[A-Za-z0-9][A-Za-z0-9_.:-]*)*,?', 'rootname': _WORD, 'groupname': _WORD, 'rootid': r'[0-9]+',
 'groupid': r'[0-9]+', 'domname': r'[A-Za-z0-9_][A-Za-z0-9_.-]*', 'domsrv': _HOST, 'domip': _HOST, 'domadmin': _GROUP}
CREATE_FIELDS = {'NFS': 'rootname rootid groupname groupid', 'ISCSI': 'portalport initiators', 'CIFSdom': 'domname domsrv domip domadmin', 'CIFS': 'groups', 'HOME': 'groups'}

def field_refusal(data, fields):
 for key in fields.split():
  if key in data and not re.fullmatch(FIELD_FORM[key], str(data[key])):
   return {'response': 'error', 'error': 'badfield', 'field': key, 'message': 'not a valid value for '+key+': nothing changed'}
 for key in data:
  if key != 'initiators' and re.search(r'[\x00-\x1f\x7f]', str(data[key])):
   return {'response': 'error', 'error': 'badfield', 'field': key, 'message': 'a control character in '+key+': nothing changed'}
 return None

def script_type(vtype):
 # type of a volume -> the VolumeChange/VolumeDelete script that serves it: a domain share is 'CIFSdom' or 'CIFS_<domain>', a home 'HOMEE'
 vtype = str(vtype)
 return 'CIFS' if vtype.startswith(('CIFSdom', 'CIFS_')) else 'HOME' if vtype == 'HOMEE' else vtype

def volume_named(name, vtype):
 # QSD5.344: (volume, script type, None) of the volume with exactly this name and of this type, else (None, None, refusal).  The first
 # volume with the text in its name was taken, and the type of the request was believed: a user with CIFS only could delete an NFS
 # volume.  The short name (without the _<id> that VolumeCreate* adds) counts when exactly one volume has it
 name, vols = str(name), allinfo.get('volumes', {})
 found = [name] if name in vols else [ v for v in vols if re.sub(r'_[0-9]+$', '', v) == name ]
 if len(found) == 1 and script_type(vols[found[0]].get('prot')) == script_type(vtype):
  return found[0], script_type(vtype), None
 if not found:
  err, why = 'novolume', 'there is no volume '+name
 elif len(found) > 1:
  err, why = 'ambiguous', 'more than one volume is called '+name+', use the full name'
 else:
  err, why = 'wrongtype', found[0]+' is not a '+str(vtype)+' volume'
 return None, None, {'response': 'error', 'error': err, 'volume': name, 'message': why+': nothing changed'}

@app.route('/api/v1/volumes/config', methods=['GET','POST'])
@login_required
@audit_command
def volumeconfig(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # ISCSI has its own refusal below
 refusal = None if data['type'] == 'ISCSI' else no_privilege(script_type(data['type']), data)
 return refusal or volumeconfig_apply(data)

# the body of volumes/config; users/userhomechange (QSD5.324) calls it too, with a clean request for the user's HOME volume
def volumeconfig_apply(data):
 global allinfo, myhost
 getalltime()
 volname, voltype, refusal = volume_named(data.get('volume'), data.get('type'))
 if refusal:
  return refusal
 refusal = field_refusal(dict(data, groups=data.get('groups') or 'NoGroup'), 'groups Subnet statusmount portalport')
 inis = [ x for x in re.split(r'[\s,]+', str(data.get('initiators', ''))) if x ]
 if inis and not refusal:
  refusal = field_refusal({'initiators': ','.join(inis)}, 'initiators')
 if refusal:
  return dict(refusal, volume=volname, changestatus='refused')
 data['volume'], data['type'] = volname, voltype
 volume = allinfo['volumes'][data['volume']]
 # QSD5.317: an explicit quota is validated here and passed to VolumeChange<type> as $4; without one $4 is 'keep' (no change).
 # It is never copied onto the cached volume record (that holds the applied quota in GB, read from zfs).
 reqquota = data.pop('quota', None)
 newquota, quotagb = 'keep', None
 if reqquota is not None and str(reqquota).strip() != '':
  if 'ISCSI' in data['type']:
   return {'response': 'error', 'volume': data['volume'], 'message': 'changing the size of an iSCSI volume is not supported (quota not changed)'}
  newquota, quotagb = quota_parse(reqquota)
  if newquota is None:
   return {'response': 'error', 'volume': data['volume'], 'message': quotagb+' (quota not changed)'}
  try:
   usedgb = float(volume.get('used', 0) or 0)
   # a thick volume's used counts its own refreservation: data + snapshots (MB) is what must fit (VolumeQuotaChange checks exactly)
   usedgb = min(usedgb, (float(volume.get('referenced', 0) or 0)+float(volume.get('usedbysnapshots', 0) or 0))/1024)
  except (TypeError, ValueError):
   usedgb = 0.0
  if newquota != 'none' and quotagb < usedgb:
   return {'response': 'error', 'volume': data['volume'], 'message': 'quota '+newquota+' is below the used space of the volume ('+str(round(usedgb, 2))+' GB): quota not changed'}
 data['owner'] = volume['host']
 if 'ipaddress' not in data:
   data['ipaddress'] = volume['ipaddress']
 else:
    datatype = ip_context(volume['prot'])

    if data['ipaddress'] != volume['ipaddress']:
        isvu =  int(is_valid_ip(data['ipaddress']))+int(is_unique_ip(data['ipaddress'],datatype))
        if isvu == 0:
            print('ip is valid')
        else:
            # QSD5.324 (test 655 step 4): a refused address is an error with a message (it was the request echoed back: a
            # silent "success" with nothing changed)
            if isvu < 100:
                logmsg.sendlog('IPaddrfa','error','system',data['user'])
                err, msg = 'badip', str(data['ipaddress'])+' is not a valid IP address'
            else:
                logmsg.sendlog('IPadduqfa','error','system',data['user'])
                err, msg = 'ipinuse', 'the address '+str(data['ipaddress'])+' is already used by a node, the cluster, a partner or a volume that may not share it'
            return {'response': 'error', 'error': err, 'volume': data['volume'], 'changestatus': 'refused', 'message': msg+': nothing changed'}
 if data['owner'] == leader:
  ownerip = leaderip
 else:
  ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 datastr = ''
 data['owner'] = allinfo['hosts'][allinfo['pools'][volume['pool']]['host']]['name']
 if 'ISCSI' in data['type']:
  # QSD5.322 (test 650): refused before anything is queued when the user lacks the ISCSI privilege (VolumeChangeISCSI checks
  # again and reports refused/noprivilege)
  if not has_privilege('ISCSI', data.get('user', '')):
   return {'response': 'error', 'volume': data['volume'], 'changestatus': 'refused', 'message': 'no ISCSI privilege: the LUN was not changed'}
  # QSD5.323 (test 653): CHAP change. No chapuser/chappas = keep the current CHAP setting; chappas alone = new secret for the
  # current user; chapuser alone = new user, same secret; both empty = CHAP off. Checked before anything is queued.
  curon = chap_on(volume.get('chappas'))
  curuser = str(volume.get('chapuser', '')) if curon else ''
  hasuser, haspas = 'chapuser' in data, 'chappas' in data
  reqpas = str(data.pop('chappas', '') or '')
  requser = str(data.get('chapuser', '') or '')
  chappas = CHAP_SET if curon else CHAP_NONE
  newuser = curuser
  if haspas and reqpas:
   newuser = requser or curuser
   err, msg = chap_check(newuser, reqpas)
  elif (haspas or hasuser) and not requser:
   newuser, err, msg = '', None, None
   chappas = CHAP_NONE
  elif hasuser:
   newuser = requser
   err, msg = chap_check(requser, 'x'*12) if curon else ('chapincomplete', 'CHAP needs both chapuser and chappas (this LUN has no CHAP yet): nothing changed')
  else:
   err, msg = None, None
  if not err:
   err, msg = chap_mixcheck(data['ipaddress'], data['volume'], newuser)
  if err:
   return {'response': 'error', 'error': err, 'volume': data['volume'], 'changestatus': 'refused', 'message': msg}
  if haspas and reqpas:
   chappas = chap_encrypt(reqpas)
   reqpas = ''
   if not chappas:
    return {'response': 'error', 'error': 'chapencrypt', 'volume': data['volume'], 'changestatus': 'refused', 'message': 'the CHAP secret could not be stored: nothing changed'}
  data['chapuser'] = newuser if newuser else CHAP_NONE
  if 'initiators' not in data:
   data['initiators'] = volume['initiators']
  # one positional argument: IQNs separated by commas (space, comma or new line accepted); an empty list is the sentinel, so the
  # script's arguments cannot shift
  inis = [x for x in re.split(r'[\s,]+', str(data['initiators'])) if x and x != 'This_lun_is_not_mapped']
  data['initiators'] = ','.join(inis) if inis else 'This_lun_is_not_mapped'
  if 'portalport' not in data:
   data['portalport'] = volume['portalport']
  data['portalport'] = str(data['portalport'])
  # only the volume fields go into the cached record (never the token, the CHAP secret or the request's response field)
  for ele in ('ipaddress', 'portalport', 'initiators'):
   volume[ele] = data[ele]
  volume['chapuser'] = data['chapuser']
  volume['chappas'] = CHAP_SET if chap_on(chappas) else CHAP_NONE
  data['chap'] = chap_on(chappas)
  if not data['chap']:
   data['chapuser'] = CHAP_NONE
  datastr =volume['pool']+' '+volume['name']+' '+str(volume['quota'])+' '+data['ipaddress']+' '+str(volume['Subnet'])+' '+data['portalport']+' '+data['initiators']+' '+data['chapuser']+' '+chappas+' '+volume['statusmount']+' '+data['user']+' '+data['owner']+' '+data['user']
 else:

  if 'groups' in data and len(data['groups']) < 1: 
   data['groups'] = 'NoGroup'
  if 'groups' in data:
   data['groups'] = only_everyone(data['groups'])
  # QSD5.344: only what a change may set: name, pool and host of the request reached another volume, its token stayed in the record
  for ele in ('groups', 'ipaddress', 'Subnet', 'statusmount', 'user'):
   if ele in data:
    volume[ele] = data[ele]
  datastr = volume['pool']+' '+volume['name']+' '+newquota+' '+volume['groups']+' '+volume['ipaddress']+' '+str(volume['Subnet'])+' '+volume['statusmount']+' '+volume['host']+' '+volume['user']
  print('33333333333333333333333333333333333333333333333#############################')
  print('volume',volume)
  print('owner',ownerip)
  print('33333333333333333333333333333333333333333333333#############################')
 qkey = 'quotachange/'+data['volume']
 if newquota != 'keep':
  try:
   _delleader(leaderip, qkey)
  except Exception:
   pass
 ckey = 'volchange/'+volume['name']
 if 'ISCSI' in data['type']:
  try:
   _delleader(leaderip, ckey)
  except Exception:
   pass
 cmndstring = '/TopStor/VolumeChange'+data['type']+' '+leaderip+' '+datastr
 postchange(cmndstring,data['owner'])
 if 'ISCSI' in data['type']:
  # QSD5.322 (test 650): the change runs on the owner (queued); VolumeChangeISCSI writes volchange/<volume> = ok | refused/<code> |
  # failed/<code> to the leader's etcd, so the reply says applied only after the owner confirmed it
  answer = ''
  for _i in range(60):
   time.sleep(1)
   try:
    answer = str(_getleader(leaderip, ckey)[0])
   except Exception:
    answer = ''
   if answer == 'ok' or answer.startswith('refused/') or answer.startswith('failed/'):
    break
  if answer == 'ok':
   data['changestatus'] = 'applied'
  elif answer.startswith('refused/') or answer.startswith('failed/'):
   data['response'] = 'error'
   data['changestatus'] = answer.split('/')[0]
   data['message'] = 'the LUN change was not applied ('+answer+', see the notifications)'
  else:
   data['changestatus'] = 'pending'
   data['message'] = 'the LUN change is queued on '+data['owner']+' and not confirmed yet (see the notifications)'
 if newquota != 'keep':
  # the change runs on the owner (queued): VolumeQuotaChange writes quotachange/<volume> = ok/<quota> | refused/<code> to the
  # leader's etcd; the reply reports the quota as applied only after that answer
  data['quotarequested'] = newquota
  answer = ''
  for _i in range(40):
   time.sleep(1)
   try:
    answer = str(_getleader(leaderip, qkey)[0])
   except Exception:
    answer = ''
   if answer.startswith('ok/') or answer.startswith('refused/'):
    break
  if answer.startswith('ok/'):
   data['quota'] = newquota
   data['quotastatus'] = 'applied'
  elif answer.startswith('refused/'):
   data['response'] = 'error'
   data['quotastatus'] = 'refused'
   data['message'] = 'quota '+newquota+' not applied: '+QUOTA_REFUSED.get(answer.split('/')[1], answer.split('/')[1])
  else:
   data['quotastatus'] = 'pending'
   data['message'] = 'quota change to '+newquota+' is queued on '+data['owner']+' and not confirmed yet (see the notifications)'
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 #config(data)
 if data.get('chapuser') == CHAP_NONE:
  data['chapuser'] = ''
 return data

# QSD5.324 (test 655 step 4b): the Users page changes the quota (Volsize, GB) and/or the address (HomeAddress, HomeSubnet) of a
# user's home folder. The route did not exist (404). Checked here, then applied by the same VolumeChangeHOME call as volumes/config
# (quota by VolumeQuotaChange, the address moved on the owner); usersinfo/<user> keeps the applied size.
@app.route('/api/v1/users/userhomechange', methods=['GET','POST'])
@login_required
@audit_command
def userhomechange(data):
 global allinfo
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 name = str(data.get('name', ''))
 def refused(err, msg):
  return {'response': 'error', 'error': err, 'name': name, 'message': msg+': nothing changed'}
 if not has_privilege('HOME', data['user']):
  return refused('noprivilege', 'no HOME privilege')
 info = home_userinfo(name)
 if info is None:
  return refused('nouser', 'there is no user '+name)
 pool = home_pool_of(name)
 if not pool or pool == 'NoHome':
  return refused('nohome', 'user '+name+' has no home folder')
 getalltime()
 homevol = None
 for vname, vol in allinfo.get('volumes', {}).items():
  if 'HOME' in str(vol.get('prot', '')) and vname.rsplit('_', 1)[0] == name:
   homevol = vname
   break
 if homevol is None:
  return refused('nohome', 'the home folder of user '+name+' was not found')
 vol = allinfo['volumes'][homevol]
 req = {'volume': homevol, 'type': 'HOME', 'token': data.get('token', ''), 'user': data['user'], 'response': data['response']}
 size = str(data.get('Volsize', '') or '').strip()
 if size:
  newquota, quotagb = quota_parse(size)
  if newquota is None:
   return refused('badsize', quotagb)
  req['quota'] = size
 addr = str(data.get('HomeAddress', '') or '').strip()
 if addr and addr not in ('NoAddress', str(vol.get('ipaddress', ''))):
  if int(is_valid_ip(addr)):
   return refused('badip', addr+' is not a valid IP address')
  if int(is_unique_ip(addr, ip_context('HOME'))):
   return refused('ipinuse', 'the address '+addr+' is already used by a node, the cluster, a partner or a volume that may not share it')
  req['ipaddress'] = addr
  req['Subnet'] = str(data.get('HomeSubnet', '') or vol.get('Subnet', '24'))
 if 'quota' not in req and 'ipaddress' not in req:
  return {'response': 'accepted', 'name': name, 'volume': homevol, 'message': 'nothing to change'}
 reply = volumeconfig_apply(req)
 out = {'response': 'error' if reply.get('response') == 'error' else 'accepted', 'name': name, 'volume': homevol}
 for key in ('error', 'message', 'changestatus', 'quotastatus', 'quotarequested', 'quota', 'ipaddress', 'Subnet'):
  if key in reply:
   out[key] = reply[key]
 if reply.get('quotastatus') == 'applied':
  # the size the Users page lists (userlist reads the volume's quota first, this record is the fall back)
  parts = info.split('/')
  if len(parts) > 3:
   parts[3] = reply['quota']
   try:
    put(leaderip, 'usersinfo/'+name, '/'.join(parts))
    # QSD5.341 (test 678 step 2): the members copy the changed record on a priv request (checksyncs synckeys usersinfo/<user>)
    privstamp = 'priv_'+name+'_'+str(time.time_ns())
    put(leaderip, 'sync/priv/'+name+'/request', privstamp)
    put(leaderip, 'sync/priv/'+name+'/request/'+str(get('leader')[0]), privstamp)
   except Exception as e:
    print('userhomechange usersinfo update failed:', e)
 return out

@app.route('/api/v1/user/changepass', methods=['GET','POST'])
@login_required
@audit_command
def changepass(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # QSD5.344: a user changes his own password; another user's needs the privilege Box_Users; admin's only admin/system.  The
 # whole request went to Hostconfig.config(), which also changes alias, addresses, NTP, DNS ...: now only these three fields go
 # on.  The answer no longer repeats the request (password, token); 'error' as in the maintainer's qcv-merged-20261123.
 user, target = data['response'], str(data['username'])
 reply = {'response': user, 'username': target}
 if user not in ('admin', 'system') and target != user and (target == 'admin' or not has_privilege('Box_Users', user)):
  logmsg.sendlog('Priv1004','error','system',user)
  return dict(reply, error='noprivilege', message='not authorized: the password was not changed')
 if target != 'admin' and str(get('usersinfo/'+target)[0]) in ('_1', '-1', '', 'None'):
  return dict(reply, error='nouser', message='there is no user '+target)
 config(leader, leaderip, myhost, {'user': user, 'username': target, 'password': data['password']})
 if check_password(data['password']):      # config() refused it with the same check and logged it
  return dict(reply, error='badpassword', message='password refused: '+check_password(data['password']))
 end_sessions(target, data['token'] if target == user else '')     # the session that made the change may stay
 return reply



def alias_owner(alias, name):
 # QSD5.332 (test 670 step 5): the other host whose alias/<host> equals alias (case-insensitive), else ''. '_1' = no alias.
 want = str(alias).strip().lower()
 if not want or want == '_1':
  return ''
 for key, val in [x for x in get('alias', '--prefix') if isinstance(x, tuple)]:
  host = str(key).split('/', 1)[-1]
  if str(key).startswith('alias/') and host != str(name) and str(val).strip().lower() == want:
   return host
 return ''

@app.route('/api/v1/hosts/config', methods=['GET','POST'])
@login_required
@audit_command
def hostconfig(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # Node Config is the privilege 'Error' (usersauth); it used to be only a hint for the UI
 if not has_privilege('Error', data['response']):
  logmsg.sendlog('Priv1004','error','system',data['response'])
  data['error'] = 'noprivilege'
  return data
 data.pop('password', None)     # QSD5.344: config() would set the password of 'username' with it; only user/changepass does that
 if 'ipaddr' in data:
    isvu =  int(is_valid_ip(data['ipaddr']))+int(is_unique_ip(data['ipaddr']))
    if isvu == 0:
        print('ip is valid')
    else:
        if isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',loggedusers[data['token']]['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',loggedusers[data['token']]['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',loggedusers[data['token']]['user'])
        return data
 if 'cluster' in data:
    dataip = data['cluster'].split('/')[0]   
    isvu =  int(is_valid_ip(dataip))+int(is_unique_ip(dataip))
    if 'ipaddr' in data:
        if dataip == data['ipaddr']:
            isvu = 1
    if isvu == 0:
        print('ip is valid')
    else:
        if isvu == 1:
            logmsg.sendlog('IPaddrclufa','error','system',loggedusers[data['token']]['user'])
        elif isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',loggedusers[data['token']]['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',loggedusers[data['token']]['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',loggedusers[data['token']]['user'])
        return data
 # QSD5.332 (test 670 step 5): two nodes with the same alias are shown under one name and the UI picks a node by name or
 # alias, so it could act on the wrong node. Refuse an alias another host already has (case-insensitive; '_1' = no alias).
 if data.get('alias') and data.get('name'):
    other = alias_owner(data['alias'], data['name'])
    if other:
        logmsg.sendlog('HostManual1fa5','error',data.get('user', data['response']),data['alias'],other)
        return {'response': 'error', 'error': 'duplicate alias', 'name': data['name'], 'alias': data['alias'],
                'message': 'Name refused: '+data['alias']+' is already the name of node '+other+'; choose another name'}
 # QSD5.334 (test 672 step 3): an NTP server that is not a valid IPv4 address or host name (e.g. 'ntp..bad') is refused
 if 'ntp' in data and ntp_refusal(data['ntp']):
    why = ntp_refusal(data['ntp'])
    logmsg.sendlog('HostManual1fa9','error',data.get('user', data['response']),str(data['ntp']).replace(' ','_'))
    return {'response': 'error', 'error': 'invalid ntp', 'name': data.get('name', ''), 'ntp': data['ntp'],
            'message': 'NTP server refused: '+str(data['ntp'])+' is '+why+'; use an IPv4 address or a host name'}

 datastr = ''
 for ele in data:
  datastr += ele+'='+data[ele]+' '
 datastr = datastr[:-1]
 print('#############################')
 print(masked(data))
 print('###########################')

 if 'discovered' in data:
  dleaderip = leaderip
  dleader   = get(dleaderip, 'leader')[0]
  config(dleader, dleaderip, myhost, data)
  return data

 config(leader, leaderip, myhost, data)
 return data

@app.route('/api/v1/hosts/joincluster', methods=['GET','POST'])
@login_required
@audit_command
def hostjoincluster(data):
 global leaderip, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 data['user'] = data['response']
 if not has_privilege('Error', data['user']):
  logmsg.sendlog('Priv1004','error','system',data['user'])
  data['joinstatus'] = 'noprivilege'
  return data
 # optional changes made together with the join: they travel to the node in tojoin/<name>
 if data.get('ipaddr'):
  isvu = int(is_valid_ip(data['ipaddr']))+int(is_unique_ip(data['ipaddr']))
  if isvu != 0:
   if isvu < 100:
    logmsg.sendlog('IPaddrfa','error','system',data['user'])
   else:
    logmsg.sendlog('IPadduqfa','error','system',data['user'])
   data['joinstatus'] = 'invalid ip'
   return data
  if data.get('ipaddrsubnet') and not (str(data['ipaddrsubnet']).isdigit() and 1 <= int(data['ipaddrsubnet']) <= 32):
   data['joinstatus'] = 'invalid subnet'
   return data
 if data.get('alias') and ('|' in data['alias'] or '=' in data['alias']):
  data['joinstatus'] = 'invalid alias'
  return data
 discover()
 data['leaderip'] = leaderip
 data ['myhost'] = myhost
 Joincluster.do(data) 
 cmndstring = '/TopStor/promserver.sh '+leaderip+' from fapi'
 postchange(cmndstring)
 return data


@app.route('/api/v1/hosts/evacuate', methods=['GET','POST'])
@login_required
@audit_command
def hostevacuate(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 refusal = no_privilege('Cluster', data)
 if refusal:
  return refusal
 data['user'] = data['response']
 #with open('/root/Evacuate','w') as f:
  #f.write(" ".join([leaderip, myhost, data['name'], data['user']]))
 discover()
 Evacuate.do(leaderip, myhost, data['name'], data['user']) 
 return data

def iscsi_sessions(owner, volume):
 # QSD5.331 (test 665 step 6): the remote initiators logged in to the LIO target of an iSCSI volume, from the key
 # connections/<owner>/<volume> that pace/activeusers.py keeps on the owner (the cluster's own :t1 disk targets are left out
 # there); the cluster nodes' own addresses are left out here too. Returns ['<initiator>@<client ip>', ...].
 nodeips = [str(h.get('ipaddress', '')) for h in allinfo.get('hosts', {}).values() if isinstance(h, dict)]
 found = []
 for key, val in [x for x in get('connections/'+str(owner)+'/'+str(volume), '--prefix') if isinstance(x, tuple)]:
  if key != 'connections/'+str(owner)+'/'+str(volume):
   continue
  try:
   entries = json.loads(val)
  except Exception:
   continue
  for e in entries if isinstance(entries, list) else []:
   if isinstance(e, dict) and e.get('proto') == 'iSCSI' and str(e.get('device', '')) not in nodeips:
    found.append(str(e.get('user', ''))+'@'+str(e.get('device', '')))
 return found

@app.route('/api/v1/volumes/snapshots/snaprollback', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotrol(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 volume = allinfo['snapshots'][data['name']]['volume']
 pool = allinfo['snapshots'][data['name']]['pool']
 data['owner'] = allinfo['snapshots'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 # QSD5.331 (test 665 step 6): zfs rollback of a zvol swaps the blocks under a logged-in initiator without any error or
 # unit attention (silent corruption of the client's file system). Refuse it while a remote initiator is logged in;
 # SnapShotRollback checks LIO again on the owner. NFS/CIFS volumes have no iSCSI entries, so they are not affected.
 busy = iscsi_sessions(data['owner'], volume)
 if busy:
  logmsg.sendlog('Snap1048', 'error', data['user'], volume+'/'+data['name'], busy[0])
  return {'response': 'error', 'error': 'busy', 'name': data['name'], 'sessions': busy,
          'message': 'Rollback refused: dataset busy (iSCSI session active): initiator '+', '.join(busy)+' is logged in to volume '
                     +volume+'; log the initiator out first'}
 cmndstring = "/TopStor/SnapShotRollback "+pool+" "+volume+" "+data['name']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
 print('##################################')
 print(masked(data))
 print('################################333')
# sendhost(ownerip, str(msg),'recvreply',myhost)
        		 
 return data


@app.route('/api/v1/volumes/snapshots/perioddelete', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotperioddel(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 data['owner'] = allinfo['snapperiods'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/SnapShotPeriodDelete "+leaderip+" "+data['name']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return data  


@app.route('/api/v1/volumes/snapshots/snapshotdel', methods=['GET','POST'])
@login_required
@audit_command
def volumesnapshotdel(data):
 global allinfo, myhost 
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 getalltime()
 volume = allinfo['snapshots'][data['name']]['volume']
 pool = allinfo['snapshots'][data['name']]['pool']
 data['owner'] = allinfo['snapshots'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/SnapShotDelete "+pool+" "+volume+" "+data['name']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
 print('##################################')
 print(masked(data))
 print('################################333')
# sendhost(ownerip, str(msg),'recvreply',myhost)
        		 
 return data

@app.route('/api/v1/volumes/volumeactive', methods=['GET','POST'])
@login_required
@audit_command
def volumeactive(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 pool = allinfo['volumes'][data['name']]['pool']
 prot = allinfo['volumes'][data['name']]['prot']
 data['owner'] = allinfo['volumes'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/Volumeactive.py "+leaderip+" "+myhost+" "+pool+" "+data['name']+" "+prot+" "+data['active']+" "+data['user']
 postchange(cmndstring,data['owner'])
 print('##################################')
 print('volumeactive',hide(cmndstring))
 print('##################################')
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
# sendhost(ownerip, str(msg),'recvreply',myhost)
 return data



@app.route('/api/v1/volumes/volumedel', methods=['GET','POST'])
@login_required
@audit_command
def volumedel(data):
 global allinfo, myhost
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 refusal = no_privilege(script_type(data['type']), data)
 if refusal:
  return refusal
 getalltime()
 volname, voltype, refusal = volume_named(data.get('name'), data.get('type'))
 if refusal:
  return refusal
 data['name'], data['type'] = volname, voltype
 pool = allinfo['volumes'][data['name']]['pool']
 data['owner'] = allinfo['volumes'][data['name']]['host']
 ownerip = allinfo['hosts'][data['owner']]['ipaddress']
 cmndstring = "/TopStor/VolumeDelete"+data['type']+" "+leaderip+" "+pool+" "+data['name']+" "+data['type']+" "+data['user']
 postchange(cmndstring,data['owner'])
# z= cmndstring.split(' ')
# msg={'req': 'Pumpthis', 'reply':z}
 print('##################################')
 print(masked(data))
 print('################################333')
# sendhost(ownerip, str(msg),'recvreply',myhost)
        		 
 return data

@app.route('/api/v1/groups/groupdel', methods=['GET','POST'])
@login_required
@audit_command
def groupdel(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('name') == EVERYONE:
  data['error'] = 'everyonefixed'
  return data
 cmndstring = '/TopStor/UnixDelGroup '+leaderip+' '+data.get('name')+' '+data['user'] 
 postchange(cmndstring)
 return data

@app.route('/api/v1/partners/partnerdel', methods=['GET','POST'])
@login_required
@audit_command
def partnerdel(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 cmndstring = '/TopStor/PartnerDel.py '+data.get('name')+' no '+data['user']
 postchange(cmndstring)
 return data



@app.route('/api/v1/users/userdel', methods=['GET','POST'])
@login_required
@audit_command
def userdel(data):
 global allinfo
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # QSD5.344: UnixDelUser checks this too, but later; ending the sessions, the home folder and the NFS tenant path did not wait for it
 if not has_privilege('Box_Users', data['user']):
  logmsg.sendlog('Priv1004','error','system',data['user'])
  return {'response': data['response'], 'error': 'noprivilege'}
 if data['tenant'] == 'Cluster':
    cmndstring = '/TopStor/UnixDelUser '+leaderip+' '+data.get('name')+' '+data['user']
    postchange(cmndstring)
    # QSD5.344: his sessions end now (UnixDelUser is only queued; it refuses these three names)
    if data.get('name') not in ('admin', 'Everyone', 'NoUser'):
     end_sessions(data['name'])
    # the home folder of the user goes with the user (its dataset is <user>_<id>, protocol HOME)
    if data.get('name') not in ('admin', 'Everyone', 'NoUser'):
     getalltime()
     for volname, vol in list(allinfo['volumes'].items()):
      if vol.get('prot') in ('HOME', 'HOMEE') and volname.rsplit('_',1)[0] == data.get('name'):
       postchange('/TopStor/VolumeDeleteHOME '+leaderip+' '+vol['pool']+' '+volname+' HOME '+data['user'], vol['host'])
 else:
    return TenantDelUser(data)
 return data

@app.route('/api/v1/groups/UnixAddgroup', methods=['GET','POST'])
@login_required
@audit_command
def UnixAddGroup(data):
 global allusers, allgroups
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if data.get('name') == EVERYONE:
  data['error'] = 'everyonefixed'
  return data
 usrstr = ''
 usrs = str(data.get('users', ''))
 try:
  api_users_userslist({'response': 'admin', 'tenant': 'Cluster'})
 except Exception:
  pass
 if len(usrs) < 1 or usrs == 'NoUser':
  usrstr = 'NoUser'
 else:
  for usr in usrs.split(','):
   matched = False
   for suser in allusers:
    if str(suser.get('id')) == str(usr) or suser.get('name') == str(usr):
     usrstr += suser['name']+','
     matched = True
     break
   if not matched and usr:
    usrstr += str(usr)+','
  usrstr = usrstr.rstrip(',')
 if not usrstr:
  usrstr = 'NoUser'

 if int(is_unique_name(data['name']))==1000:
    logmsg.sendlog('IPnamuqfa','error','system',loggedusers[data['token']]['user'])
    return data
 cmndstring = '/TopStor/UnixAddGroup '+leaderip+' '+data['name']+' users'+usrstr+' '+data['user']
 postchange(cmndstring)
 return data

PARTNER_PORT_MIN = 3001
PARTNER_PORT_MAX = 8000

def partner_ports_used():
 # ports already given to a partner entry:  Partner/<alias>_<type> = <ip>/<type>/<port>/<phrase>
 used = set()
 try:
  for partner in etcdgetjson(leaderip,'Partner/','--prefix'):
   split = partner["prop"].split('/')
   if len(split) > 2:
    used.add(str(split[2]).strip())
 except Exception as e:
  print('partner_ports_used:', e)
 return used

def port_listening(port):
 # a listener of this node holds the port (ss), or it cannot be bound (bind test)
 try:
  out = subprocess.run(['ss','-ltnH'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10).stdout.decode('utf-8','replace')
  for line in out.split('\n'):
   cols = line.split()
   if len(cols) > 3 and cols[3].rsplit(':',1)[-1] == str(port):
    return True
 except Exception as e:
  print('port_listening ss:', e)
 sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
 try:
  sock.bind(('0.0.0.0', int(port)))
  return False
 except OSError:
  return True
 finally:
  sock.close()

def partner_port_free(port, used=None):
 try:
  port = int(str(port).strip())
 except (TypeError, ValueError):
  return False
 if port < PARTNER_PORT_MIN or port > PARTNER_PORT_MAX:
  return False
 if used is None:
  used = partner_ports_used()
 return str(port) not in used and not port_listening(port)

@app.route('/api/v1/partners/freeport', methods=['GET'])
@login_required
@audit_command
def api_partners_freeport(data):
 # a random free port in 3001..8000 for a new partner; no side effects
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 import random
 used = partner_ports_used()
 for _ in range(50):
  port = random.randint(PARTNER_PORT_MIN, PARTNER_PORT_MAX)
  if partner_port_free(port, used):
   return {'port': port}
 return {'port': 0, 'response': 'select another port'}

@app.route('/api/v1/partners/AddPartner', methods=['GET','POST'])
@login_required
@audit_command
def AddPartner(data):
 if 'baduser' in data['response']:
  return {'response': 'baduser'} 
 isvu =  int(is_valid_ip(data['ip']))+int(is_unique_ip(data['ip']))
 if isvu == 0:
        print('ip is valid')
 else:
        if isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',loggedusers[data['token']]['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',loggedusers[data['token']]['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',loggedusers[data['token']]['user'])
        return data

 # the port must be 3001-8000, not used by another partner and not listened on by this node: nothing is authorized otherwise
 if 'port' not in data or not partner_port_free(data['port']):
  logmsg.sendlog('Partnportfa','error','system',loggedusers[data['token']]['user'])
  return 'select another port'

 print('##########################33333')
 print(masked(data))
 print('##########################33333')
 cmdstring = '/TopStor/PartnerAdd.py '+data['ip']+' '+data['alias']+' '+data['type']+' '+data['port']+' '+data['pass']+' '+data['user'] + ' init'
 postchange(cmdstring)
 return data


def tenant_volume(data):
 # QSD5.344: (host, pool, etcd value) of the NFS volume with exactly this name for a caller with Box_Users, else the refusal.  The
 # volume was the first etcd record with the text somewhere in it (v1 found v10), and any logged-in user was served
 if not has_privilege('Box_Users', data['response']):
  logmsg.sendlog('Priv1004','error','system',data['response'])
  return {'response': data['response'], 'error': 'noprivilege'}
 for key, val in get('volumes/NFS/', '--prefix'):
  part = key.split('/')
  if len(part) == 5 and part[4] == data['tenant']:
   return part[2], part[3], val
 return {'response': data['response'], 'error': 'notnfs'}

@app.route('/api/v1/tenant/adduser', methods=['GET','POST'])
@login_required
@audit_command
def TenantAddUser(data):
 global allgroups, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 vol = tenant_volume(data)
 if isinstance(vol, dict):
  return vol
 data['owner'], pool, volval = vol
 grp = data['groups']
 if str(grp) != '0' and str(grp) != volval.split('_u_')[2].split(':')[0]:
     grp = 'NoGroup'
 cmndstring = '/TopStor/TenantAddUser '+leaderip+' '+data['response']+' '+pool+' '+data['tenant']+' '+data['name']+' '+data['userid']+' '+grp
 postchange(cmndstring,data['owner'])
 return data
 
def TenantDelUser(data):
 global allgroups, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 vol = tenant_volume(data)
 if isinstance(vol, dict):
  return vol
 data['owner'], pool, _ = vol
 cmndstring = '/TopStor/TenantDelUser '+leaderip+' '+data['response']+' '+pool+' '+data['tenant']+' '+data['name']
 postchange(cmndstring,data['owner'])
 return data



@app.route('/api/v1/users/UnixAddUser', methods=['GET','POST'])
@login_required
@audit_command
def UnixAddUser(data):
 global allgroups, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 # Guards (uservalid.py): name of 3-32 letters/digits/-, not a system account, a real password, and no second
 # user with exactly the same name.  The answer says what happened in 'adduser': 'accepted' or 'rejected: <why>'.
 for field in ('name', 'Password', 'Volpool'):
  if field not in data:
   data['adduser'] = 'rejected: the field '+field+' is missing'
   return data
 # the values as they were sent: login_required removes every blank from the parameters, so a name or a password
 # with a blank would otherwise be accepted as a different one (and the user could not log in with what was typed)
 rawname = request.args.get('name', data.get('name'))
 code, reason = check_new_user_coded(rawname, request.args.get('Password', data.get('Password')))
 if reason:
  # every rejection is reported through logmsg, with a message that says what was wrong
  logmsg.sendlog(code,'error',loggedusers[data['token']]['user'],logname(rawname))
  data['adduser'] = 'rejected: '+reason
  data['response'] = 'rejected'
  return data
 if str(get('usersinfo/'+data['name'])[0]) not in ('_1', '-1', '', 'None'):
  logmsg.sendlog('Unlin1021uu','error',loggedusers[data['token']]['user'],data['name'])
  data['adduser'] = 'rejected: a user with this name already exists'
  data['response'] = 'rejected'
  return data
 pool = data['Volpool']
 if 'NoHome' in data['Volpool'] or '-' in data['Volpool']:
  pool = 'NoHome'
 else:
    # the home pool by the same names volumes/create accepts (P1 = the first pool): an unknown pool name made the home's
    # zfs create fail, which (since test 647) removes the new user again
    pool = resolvepool(pool)
    isvu =  int(is_valid_ip(data['HomeAddress']))+int(is_unique_ip(data['HomeAddress'],'HOME'))
    if isvu == 0:
        print('ip is valid')
    else:
        if isvu < 100:
            logmsg.sendlog('IPaddrfa','error','system',loggedusers[data['token']]['user'])
        elif isvu > 10 and isvu < 120: 
            logmsg.sendlog('IPadduqfa','error','system',loggedusers[data['token']]['user'])
        else:
            logmsg.sendlog('IPnamuqfa','error','system',loggedusers[data['token']]['user'])
        return data


 if int(is_unique_name(data['name']))==1000:
    logmsg.sendlog('IPnamuqfa','error','system',loggedusers[data['token']]['user'])
    data['adduser'] = 'rejected: the name is already used by a user, a group or a volume'
    data['response'] = 'rejected'
    return data
    
 grps = data.get('groups') or ''
 groupstr = ''
 allgroups = getgroups()
 if len(grps) < 1:
  groupstr = 'NoGroup'
 else:
  for grp in grps.split(','):
   groupstr += allgroups[int(grp)][0]+','
  groupstr = groupstr[:-1]
 groupstr = with_everyone(groupstr)
 cmndstring = '/TopStor/UnixAddUser '+leaderip+' '+data.get('name')+' '+pool+' groups'+groupstr+' ' \
     +data.get('Password')+' '+str(data.get('Volsize') or '1')+'G '+data.get('HomeAddress')+' '+data.get('HomeSubnet')+' hoststub'+' '+data['user']
 print('*************************************************************************')
 print(hide(cmndstring))
 print('*************************************************************************')
 postchange(cmndstring)
 data['adduser'] = 'accepted'
 return data 

@app.route('/api/v1/volumes/grouplist', methods=['GET'])
@login_required
@audit_command
def api_volumes_groupslist(data):
 global allgroups, allusers
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 thegroup = [] 
 api_users_userslist(data)
 for group in allgroups:
  groupusers = []
  for user in allusers:
   if user['name'] in str(group[2]):
    groupusers.append(user['id'])
  if len(groupusers) < 1:
   groupusers=["NoUser"]
  thegroup.append({'text':group[0], 'id':group[1], 'users':groupusers})
 return jsonify({'results':thegroup})




@app.route('/api/v1/groups/grouplist', methods=['GET'])
@login_required
@audit_command
def api_groups_groupslist(data):
 global allgroups, allusers
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 thegroup = [] 
 api_users_userslist(data)
 for group in allgroups:
 # if group[0] == 'Everyone':
 #  continue

  groupusers = []
  for user in allusers:
   grpusrs = str(group[2]).split(',')
   for grp  in grpusrs:
    if user['name'] == grp:
     groupusers.append(user['id'])
#   if user['name'] in str(group[2]) :
#    groupusers.append(user['id'])
  if len(groupusers) < 1:
   groupusers=["NoUser"]
  thegroup.append({'name':group[0], 'id':group[1], 'users':groupusers})
 return jsonify({'allgroups':thegroup})

@app.route('/api/v1/users/userauths', methods=['GET'])
@login_required
@audit_command
def userauths(data):
 global allgroups, allusers, leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 if  data['username'] == 'admin':
  return {'auths':'true','response':data['response']}
 userlst = etcdgetjson(leaderip,'usersinfo','--prefix')
 for user in userlst:
  username = user['name'].replace('usersinfo/','')
  if username == data['username']:
   priv = '/'.join(user['prop'].split('/')[4:])
   break
 return jsonify({'auths':priv, 'response':data['response']})

@app.route('/api/v1/partners/partnerlist', methods=['GET'])
@login_required
@audit_command
def api_partners_userslist(data):
 global leaderip
 if 'baduser' in data['response']:
  return {'response': 'baduser'}
 allpartners=[]
 partnerlst = etcdgetjson(leaderip,'Partner/','--prefix')
 for partner in partnerlst:
  alias =  partner["name"].split('/')[1] 
  split = partner["prop"].split('/') 
  allpartners.append({'alias': alias, "ip":split[0], "type":split[1], "port":split[2]})
 return { "allpartners":allpartners }

@app.route('/api/v1/users/userlist', methods=['GET'])
@login_required
@audit_command
def api_users_userslist(data):
 global allgroups, allusers, leaderip
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 if 'tenant' not in data:
    data['tenant'] = 'Cluster'
 alldict = dict()
 allusers = []
 if 'Cluster' not in data['tenant']:
    userlst = get('tenant',data['tenant']+'/users')[0][1].split('/')
    grplst = get('tenant',data['tenant']+'/group')[0][1].split('/')[1]
    grpusrs = grplst.split(':')[-1]
    group = grplst.split(':')[0]
    uid=0
    for user in userlst:
        username = user.split(':')[0]
        if username == '':
            continue
        userid = user.split(':')[1]
        if username in grplst:
            grp = [0] 
        else:
            grp = 'NoGroup'
        allusers.append({"name":username, 'id':uid, 'userid':userid, "pool":'na', "size":'na', "groups":grp, 'priv':'na'})
        uid += 1
    alldict['allusers'] = allusers
    alldict['allgroups'] = [[group,0,grpusrs]]
    alldict['usersnohome'] = [] 
    return jsonify(alldict)
 userlst = etcdgetjson(leaderip,'usersinfo','--prefix')
 allgroups = getgroups()
 userdict = dict()
 for group in allgroups:
  groupid = group[1]
  grpusers = group[2].split(',')
  for grpuser in grpusers:
   if grpuser not in userdict:
    userdict[grpuser] = []
   userdict[grpuser].append(str(groupid))
 usersnohome = []
 nohomeid = 0
 uid = 0
 homes = {}
 try:
  for hv in volumesinfo('HOME'):
   hvn = hv.get('name', '')
   if '_' in hvn:
    # QSD5.324 (test 655 step 6): address AND quota from the home volume itself (zfs), so the Users page shows what is applied
    homes[hvn.rsplit('_', 1)[0]] = (hv.get('ipaddress', ''), hv.get('Subnet', '24'), hv.get('quota', ''))
 except Exception:
  pass
 localusers = []
 for user in userlst:
  username = user['name'].replace('usersinfo/','')
  userpool = user['prop'].split('/')[1]
  usersize = '' if 'NoHome' in userpool else user['prop'].split('/')[3]
  priv = '/'.join(user['prop'].split('/')[4:])
  if username not in userdict:
   groups = ['NoGroup']
  else:
   groups = userdict[username]
  hip, hsub, hquota = homes.get(username, ('', '24', ''))
  if 'NoHome' not in userpool:
   try:
    if float(hquota) > 0:
     usersize = ('%g' % round(float(hquota), 2))+'G'
   except (TypeError, ValueError):
    pass
  localusers.append({"name":username, 'id':uid, "pool":userpool, "size":usersize, "groups":groups, 'priv':priv, "HomeAddress": hip, "HomeSubnet": hsub, "ipaddress": hip})
  uid += 1
  if 'NoHome' in userpool:
   usersnohome.append({ 'id':nohomeid, 'text': username })
   nohomeid += 1 
 allusers = localusers
 alldict['allusers'] = localusers
 alldict['allgroups'] = allgroups
 alldict['usersnohome'] = usersnohome
 return jsonify(alldict)

@app.route('/api/v1/groups/userlist', methods=['GET'])
@login_required
@audit_command
def api_groups_userlist(data):
 global allusers
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 usr = []
 api_users_userslist(data)
 for user in allusers:
  usr.append({'id':user['id'],'text':user['name']})
 return jsonify({'results':usr})


@app.route('/api/v1/users/grouplist', methods=['GET'])
@login_required
@audit_command
def api_users_grouplist(data):
 global allgroups
 if 'baduser' in data['response']:
      return {'response': 'baduser'}
 grp = []
 if 'Cluster' not in data['tenant']:
    allgroups = [get('tenant',data['tenant']+'/group')[0][1].split('/')[1].split(':')[0]]
    for group in allgroups:
        grp.append({'id':0,'text':group})
 else:
    allgroups = getgroups()
    for group in allgroups:
        grp.append({'id':group[1],'text':group[0]})
 return jsonify({'results':grp, 'response':data['response']})


@app.route('/api/v1/pools/actionOnDisk', methods=['GET','POST'])
@login_required
@audit_command
def offlineOrOnlineDisk(data):
    global allinfo, myhost, leaderip
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    refusal = no_privilege('DiskGroups', data)
    if refusal:
      return refusal
    getalltime()
    action = data['action']
    pool = data['pool']
    disk = data['actualdisk'] # "scsi-*" format.
    #disk = data['actualdisk'] # "sd*" format.
    # QSD5.344: the three words go to 'zpool <action> <pool> <disk>' as they are
    if action not in ('online', 'offline'):
      return {'response': 'error', 'error': 'badaction', 'message': 'action must be online or offline: nothing changed'}
    if pool == 'pree' or pool not in allinfo['pools']:
      return {'response': 'error', 'error': 'nopool', 'message': 'there is no pool '+pool+': nothing changed'}
    if not any(x.get('pool') == pool and disk in (x.get('actualdisk'), x.get('name')) for x in allinfo['disks'].values()):
      return {'response': 'error', 'error': 'nodisk', 'message': 'the pool '+pool+' has no disk '+disk+': nothing changed'}
    data['owner'] = allinfo['pools'][pool]['host']
    ownerip = allinfo['hosts'][data['owner']]['ipaddress']
    datastr = myhost + ' ' + data['user'] + ' ' + leaderip + ' ' + action + ' ' + pool + ' ' + disk
    cmndstring = 'python /TopStor/actionOnDisk.py ' + datastr
    postchange(cmndstring,data['owner'])
#    z = cmdline.split(' ')
#    msg = {'req': 'Pumpthis', 'reply':z}
#    sendhost(ownerip, str(msg),'recvreply',myhost)
    return data

def attachment(content, mimetype, name):
    # sent from memory: the files in /TopStordata are shared by all requests
    return flask.Response(content, mimetype=mimetype, headers={'Content-Disposition': 'attachment; filename='+name})

@app.route('/api/v1/hosts/getConfig', methods=['GET','POST'])
@login_required
@audit_command
def getNodeConfigFile(data):
    global leaderip, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    nodeName = data["nodeName"]
    configs = downloadConfig(leaderip, myhost, getConfig(leaderip, myhost, only=nodeName))
    if nodeName not in configs:
        return jsonify({'response': 'error', 'message': 'no configuration received from node '+str(nodeName)}), 504
    return attachment(configs[nodeName], 'text/plain', 'config_' + nodeName + '.txt')

@app.route('/api/v1/hosts/getAllConfig', methods=['GET','POST'])
@login_required
@audit_command
def getAllConfigFiles(data):
    global leaderip, myhost
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    # QSD5.336: only the files that the ready nodes sent for THIS request (a file of an earlier request or of a stopped node is never added)
    configs = downloadConfig(leaderip, myhost, getConfig(leaderip, myhost))
    if not configs:
        return jsonify({'response': 'error', 'message': 'no configuration received from any node'}), 504
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as zipF:
        for nodeName in configs:
            zipF.writestr('config_' + nodeName + '.txt', configs[nodeName])
    return attachment(content.getvalue(), 'application/zip', 'All_Configs.zip')

def update_refusal(data):
    # QSD5.344: None when software/update may go on.  downloadSoftwareUpdate.sh reads its words by POSITION, so a missing or a split
    # value moved the others; a leading '-' is an option for wget, cp or mount, a comma in the CIFS user or password a mount option
    kind, source = data.get('source-type'), str(data.get('source') or '')
    share = kind in ('nfs', 'cifs')
    login = [ str(data.get(x) or '') for x in ('username', 'password') ] if kind == 'cifs' else []
    words = [source] + [ str(data.get(x) or '') for x in ('location', 'version') ] + login
    if kind not in ('http', 'nfs', 'cifs', 'local'):
        why = 'source-type must be http, nfs, cifs or local'
    elif not source or (share and '' in words):
        why = 'a field is missing (source; nfs and cifs: location and version; cifs: username and password)'
    elif any(re.search(r'\s', x) for x in words) or any(x.startswith('-') for x in words[:4]) or any(',' in x for x in login):
        why = 'a field has a blank, a comma or a leading -'
    elif not re.fullmatch(r'[A-Za-z0-9._-]*', words[2]):
        why = 'not a valid version'
    elif not re.match({'http': r'https?://', 'local': r'/(?!.*\.\.)'}.get(kind, r'[A-Za-z0-9.:-]+$'), source):
        why = 'not a valid source'
    else:
        return None
    return {'response': data['response'], 'error': 'invalidsource', 'message': why+': nothing queued'}

@app.route('/api/v1/software/update', methods=['GET','POST'])
@login_required
@audit_command
def updateSoftware(data):
    if data.get('response') == 'baduser':
        return {'response': 'baduser'}
    refusal = no_privilege('Uploadch', data) or update_refusal(data)
    if refusal:
        return refusal

    source_type = data.get('source-type')
    source = data.get('source')
    location = data.get('location')
    version = data.get('version')

    command = ['./downloadSoftwareUpdate.sh', f'--source-type {source_type}', f'--source {source}']

    if version:
        command.append(f'--version {version}')

    if source_type == 'cifs':
        username = data.get('username')
        password = data.get('password')
        command.extend([
            f'--location {location}',
            f'--username {username}',
            f'--password {password}'
        ])
    elif source_type == 'nfs':
        command.append(f'--location {location}')

    command_string = ' '.join(command)
    postchange(command_string, 'leader')

    # the answer repeated the password
    return {'data': ' '.join('--password ***' if x.startswith('--password ') else x for x in command)}

@app.route('/api/v1/software/localFileUpdate', methods=['GET','POST'])
@login_required
@audit_command
def localFileUpdate(data):
    if 'baduser' in data['response']:
      return {'response': 'baduser'}
    refusal = no_privilege('Uploadch', data)
    if refusal:
        return refusal
    uploaded_file = request.files['file']
    if uploaded_file.filename != '':
        if not save_upload(uploaded_file):
            logmsg.sendlog('Unlin1026', 'error', data['user'])
            return {'response': data['response'], 'error': 'badfilename'}
        return {"data": 'success'}
    return {"data": uploaded_file.filename}


@app.route('/api/v1/telemetry/heartbeat', methods=['POST', 'GET'])
def telemetry_heartbeat():
    # Write the current epoch time to a file
    try:
        with open('/tmp/ui_active_heartbeat', 'w') as f:
            f.write(str(int(time.time())))
        return {"status": "boost_active"}, 200
    except Exception as e:
        return {"error": str(e)}, 500


@app.route('/api/v1/info/summary', methods=['GET', 'POST'])
def get_service_summary():
    global leaderip # Use the globally defined leaderip from fapi.py
    
    try:
        # 1. Users and Groups (JSON data)
        # fapi.py native approach: etcdgetjson(leaderip, 'usersinfo', '--prefix')
        users_data = etcdgetjson(leaderip, 'usersinfo', '--prefix')
        users_count = len(users_data) if isinstance(users_data, list) else 0

        groups_data = etcdgetjson(leaderip, 'usersigroup', '--prefix')
        groups_count = len(groups_data) if isinstance(groups_data, list) else 0

        # 2. Pools: the live registry (hosts/<host>/current, the pools that are imported now), as pools/dgsinfo and the Pools page
        # count them; not the free-disk pseudo pool 'pree' and not the '$import' entry of a running 'zpool import'.  QSD5.339 (QC
        # test 676 step 2): the etcd prefix pools/ is an assignment marker of the import loop (written around an import, left behind
        # by a destroy), so it counted a destroyed pool for minutes.
        getalltime()
        pools_count = len([p for p in allinfo.get('pools', {}) if 'pree' not in str(p) and '$import' not in str(p)])

        # 3. Categorize Volumes (Standard data)
        # fapi.py native approach: get('vol', '--prefix')
        cifs_count = 0
        nfs_count = 0
        iscsi_count = 0

        volumes_data = get('vol', '--prefix')
        if isinstance(volumes_data, list):
            for vol in volumes_data:
                # vol is a tuple e.g., ('vol/NFS/poolname/volname', 'active')
                if isinstance(vol, (list, tuple)) and len(vol) > 0:
                    key = str(vol[0]).upper()
                    if '/CIFS' in key:
                        cifs_count += 1
                    elif '/NFS' in key:
                        nfs_count += 1
                    elif '/ISCSI' in key:
                        iscsi_count += 1

        # 4. Return the exact JSON structure React expects
        return jsonify({
            "users": users_count,
            "groups": groups_count,
            "pools": pools_count,
            "volumes": {
                "cifs": cifs_count,
                "nfs": nfs_count,
                "iscsi": iscsi_count
            }
        }), 200

    except Exception as e:
        print(f"Telemetry Summary Error: {traceback.format_exc()}")
        return jsonify({"error": str(e)}), 500
  
try:
    leaderip = str(get('leaderip')[0])
    myhost = str(get('clusternode')[0])
    myhostip = str(get('clusternodeip')[0])
    leader = str(get('leader')[0])
except Exception:
    leaderip = '10.11.11.249'
    myhost = 'dhcp877414'
    myhostip = '10.11.11.25'
    leader = 'dhcp877414'

if __name__=='__main__':
    #leader = sys.argv[2]
    #leaderip = sys.argv[1]
    # start-up log: one line per step with the seconds since the process started (/TopStordata/fapistart.log,
    # rewritten at every start).  It answers "why did the API take N seconds to come back after a take over".
    import time as _t
    _t0 = _FAPI_T0
    def _mark(step):
        try:
            with open('/TopStordata/fapistart.log', 'a') as f:
                f.write('%s +%.1fs %s\n' % (_t.strftime('%H:%M:%S', _t.gmtime()), _t.time()-_t0, step))
        except Exception:
            pass
    try:
        open('/TopStordata/fapistart.log', 'w').close()
    except Exception:
        pass
    _mark('imports done (interpreter started at '+_t.strftime('%H:%M:%S', _t.gmtime(_FAPI_T0))+')')
    leaderip = get('leaderip')[0]
    myhost = get('clusternode')[0]
    myhostip = get('clusternodeip')[0]
    leader = get('leader')[0]
    _mark('leaderip, clusternode, clusternodeip, leader read from etcd')
    logmsg.initlog(leaderip,myhost)
    initallphy(leaderip)
    _mark('logmsg.initlog + initallphy')
    #myhost = sys.argv[2]
    getalltime()
    _mark('getalltime (disks, pools, volumes) -- starting the web server now')
   #myhostip = sys.argv[5]
    app.run(host="0.0.0.0", port=5001)


