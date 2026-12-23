#!/usr/bin/python3
import socket, subprocess,sys, datetime
from uservalid import check_password
from time import sleep
from logqueue import queuethis, initqueue
from etcdgetpy import etcdget as get
from etcdput import etcdput as put
from etcddel import etcddel as dels 
from broadcasttolocal import broadcasttolocal
from broadcast import broadcast
from ast import literal_eval as mtuple
from sendhost import sendhost
from UpdateNameSpace import updatenamespace
import logmsg
from time import time as stamp
import re

def ntp_refusal(value):
 # QSD5.334 (test 672 step 3): the NTP server is written into chrony.conf of every node, so only a valid IPv4 address
 # or an RFC 1123 host name is taken (labels 1-63 letters/digits/hyphens, no leading/trailing hyphen, no empty label,
 # total <= 253). '_1' (= not set, the factory value) stays allowed. '' when fine, else the reason.
 v = str(value).strip()
 if v == '_1':
  return ''
 if re.fullmatch(r'[0-9.]+', v):
  parts = v.split('.')
  if len(parts) == 4 and all(re.fullmatch(r'\d{1,3}', p) and int(p) <= 255 for p in parts):
   return ''
  return 'not a valid IPv4 address'
 if 0 < len(v) <= 253 and all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', l) for l in v.split('.')):
  return ''
 return 'not a valid host name'

def nosecrets(arglist):
 # QSD5.344: the copy for the queue list and the debug file: no password, no session token
 return {k: ('***' if 'pass' in k.lower() or k == 'token' else v) for k, v in arglist.items()}

def config(leader, leaderip, myhost, *bargs):
 arglist = bargs[0]
 initqueue(leaderip, myhost)
 logmsg.initlog(leaderip, myhost)
 #arglist = {'ipaddr': '10.11.11.123', 'ipaddrsubnet': '24', 'id': '0', 'user': 'admin', 'name': 'dhcp32502'}
 queuethis('Hostconfig','running',nosecrets(arglist))
 enpdev='enp0s8'
 needreboot=False
 for key in arglist:
  if arglist[key] == -1:
   arglist[key] = '-1'
 with open('/TopStordata/Hostconfig','w') as f:
  f.write(str(nosecrets(arglist))+'\n')
 stampi = str(stamp())
 ######### managing port bonds ###############
 if any(key in arglist for key in ['nmports', 'cmports', 'dports', 'iports']):
  node_ip = ''
  if 'ipaddr' in arglist:
   node_ip = arglist['ipaddr']
  elif 'name' in arglist:
   node_ip_raw = get(leaderip, 'ActivePartners/' + arglist['name'])
   if node_ip_raw and node_ip_raw[0]:
    node_ip = node_ip_raw[0]

  if node_ip:
   port_assignments = {
    k: arglist[k] for k in ['nmports', 'cmports', 'dports', 'iports'] if k in arglist
   }
   manage_port_assignments(leaderip, node_ip, port_assignments, stampi, myhost)
  else:
   print(f"Error: Could not determine IP for node {arglist.get('name')} to manage ports.")
 ######### changing alias ###############
 if 'alias' in arglist:
  queuethis('Hostconfig_alias','running',arglist['user'])
  oldarg = str(get(leaderip, 'alias/'+arglist['name'])[0])
  logmsg.sendlog('HostManual1st5','info',arglist['user'],oldarg, arglist['alias'])
  # QSD5.332 (test 670 step 5): refuse an alias another host already has (case-insensitive; '_1' = no alias)
  want = str(arglist['alias']).strip().lower()
  other = [str(k).split('/',1)[-1] for k,v in [x for x in get(leaderip, 'alias','--prefix') if isinstance(x, tuple)]
           if str(k).startswith('alias/') and str(k).split('/',1)[-1] != arglist['name'] and str(v).strip().lower() == want
           and want not in ('', '_1')]
  if other:
   logmsg.sendlog('HostManual1fa5','error',arglist['user'],arglist['alias'],other[0])
  elif want in ('', '_1', '-1', 'none'):
   # QSD5.341 (test 678 step 2): '_1' (etcd's "not found") or empty = clear the alias: the key goes (the readers then show the
   # host name), never the text '_1'; the members drop their copy (checksyncs etcdonly Del)
   dels(leaderip, 'alias/'+arglist['name'], "'alias/"+arglist['name']+"'")
   dels(leaderip, 'sync', 'alias_')
   put(leaderip, 'sync/alias/Del_alias::'+arglist['name']+'_'+arglist['name']+'/request','alias_'+stampi)
   put(leaderip, 'sync/alias/Del_alias::'+arglist['name']+'_'+arglist['name']+'/request/'+myhost,'alias_'+stampi)
   logmsg.sendlog('HostManual1su5','info',arglist['user'],oldarg, arglist['name'])
  else:
   put(leaderip, 'alias/'+arglist['name'],arglist['alias'])
   dels(leaderip, 'sync', 'alias_')
   put(leaderip, 'sync/alias/Add_'+arglist['name']+'_'+arglist['alias'].replace('_',':::').replace('/',':::')+'/request','alias_'+stampi)
   put(leaderip, 'sync/alias/Add_'+arglist['name']+'_'+arglist['alias'].replace('_',':::').replace('/',':::')+'/request/'+myhost,'alias_'+stampi)
   logmsg.sendlog('HostManual1su5','info',arglist['user'],oldarg, arglist['alias'])
  queuethis('Hostconfig_alias','finish',arglist['user'])
######### changing cluster address ###############
 if 'cluster' in arglist:
  queuethis('Hostconfig_cluster','running',arglist['user'])
  oldarg = str(get(leaderip, 'namespace/mgmtip')[0])
  logmsg.sendlog('HostManual1st7','info',arglist['user'],oldarg,arglist['cluster'])
#  broadcasttolocal('namespace/mgmtip',arglist['cluster'])
  leader = get(leaderip, 'leader')[0]
  #if myhost == leader:
  # updatenamespace(arglist['cluster'],oldarg)
  put(leaderip, 'namespace/mgmtip',arglist['cluster'])
  dels(leaderip, 'sync', 'namespace_')
  if 'ipaddr' not in arglist:
    put(leaderip, 'sync/namespace/Add_'+'namespace::mgmtip_'+arglist['cluster'].replace('/','::')+'/request','namespace_'+stampi)
  logmsg.sendlog('HostManual1su7','info',arglist['user'],oldarg,arglist['cluster'])
  queuethis('Hostconfig_cluster','finish',arglist['user'])

############ changing user password ###############
 if 'password' in arglist:
  if check_password(arglist['password']):      # empty, shorter than 3, blanks, quotes ... (uservalid.py)
   logmsg.sendlog('Unlinfa12','error',arglist['user'],arglist['username'])
  else:
   print('changing password')
   queuethis('ChangeUserPass','running',arglist['user'])
   #broadcasttolocal('userhash/'+arglist['username'],arglist['password'])
   logmsg.sendlog('Unlin1012','info',arglist['user'],arglist['username'])
   cmdlinep=['/TopStor/encthis.sh',arglist['username'],arglist['password']]
   encthis=subprocess.run(cmdlinep,stdout=subprocess.PIPE).stdout.decode('utf-8').split('_result')[1]
   put(leaderip, 'usershash/'+arglist['username'], encthis)
   # only an older request of the SAME user: dels(.., 'sync', 'passwd_') removed the pending change of every user, so a
   # second change within seconds lost the first before the nodes applied it (test 671 step 3)
   dels(leaderip, 'sync/passwd/UnixChangePass_'+arglist['username']+'_', 'passwd_')
   put(leaderip, 'sync/passwd/UnixChangePass_'+arglist['username']+'_'+arglist['user']+'/request','passwd_'+stampi)
   #put(leaderip, 'sync/passwd/UnixChangePass_'+arglist['username']+'_'+arglist['user']+'/request/'+myhost,'passwd_'+stampi)
#   broadcast('UserPassChange','/TopStor/pump.sh','UnixChangePass',arglist['password'],arglist['username'],arglist['user'])
   queuethis('ChangeUserPass','finish',arglist['user'])
############ changing time zone ###############
 if 'tz' in arglist:
  queuethis('Hostconfig_tzone','running',arglist['user'])
  oldarg = str(get(leaderip, 'tz/'+myhost)[0])
  argtz = arglist['tz'].split('%')[1]
  logmsg.sendlog('HostManual1st10','info',arglist['user'],oldarg, argtz)
  leader = get(leaderip, 'leader')[0]
  put(leaderip, 'tz/'+leader,arglist['tz'])
  dels(leaderip, 'sync', 'tz_')
  put(leaderip, 'sync/tz/HostManualconfigTZ_'+'_'+arglist['tz']+'/request','tz_'+stampi)
  logmsg.sendlog('HostManual1su10','info',arglist['user'], oldarg, argtz)
  queuethis('Hostconfig_tzone','finish',arglist['user'])
########### changing ntp server ###############
 if 'ntp' in arglist and ntp_refusal(arglist['ntp']):
  # QSD5.334 (test 672 step 3): nothing is written for an invalid NTP server (fapi refuses it before; any other caller here)
  print('ntp server refused:', arglist['ntp'], ntp_refusal(arglist['ntp']))
  logmsg.sendlog('HostManual1fa9','error',arglist['user'],str(arglist['ntp']).replace(' ','_'))
 elif 'ntp' in arglist:
  queuethis('Hostconfig_ntp','running',arglist['user'])
  oldarg = str(get(leaderip, 'ntp/'+myhost)[0])
  logmsg.sendlog('HostManual1st9','info',arglist['user'],oldarg, arglist['ntp'])
  leader = get(leaderip, 'leader')[0]
  put(leaderip, 'ntp/'+leader,arglist['ntp'])
  dels(leaderip, 'sync', 'ntp_')
  put(leaderip, 'sync/ntp/HostManualconfigNTP_'+'_'+arglist['ntp']+'/request','ntp_'+stampi)
  logmsg.sendlog('HostManual1su9','info',arglist['user'],oldarg, arglist['ntp'])
  queuethis('Hostconfig_ntp','finish',arglist['user'])
########### changing dns  ###############
 if 'dnsname' in arglist:
  queuethis('Hostconfig_dns','running',arglist['user'])
  oldargname = str(get(leaderip, 'dnsname/'+myhost)[0])
  oldargsearch = str(get(leaderip, 'dnssearch/'+myhost)[0])
  if arglist['dnsname'] == "":
   arglist['dnsname'] = oldargname
  # QSD5.335 (test 673): a search list may be separated by spaces or commas; it is stored space separated
  arglist['dnssearch'] = ' '.join(str(arglist.get('dnssearch', '')).replace(',', ' ').split())
  if arglist['dnssearch'] == "":
   arglist['dnssearch'] = oldargsearch
  # '_1' = not set (the factory value): no search domain without a DNS server
  if arglist['dnsname'] == '_1':
   arglist['dnssearch'] = '_1'
  logmsg.sendlog('HostManual1st13','info',arglist['user'],oldargname, oldargsearch.replace(' ',','), arglist['dnsname'],arglist['dnssearch'].replace(' ',','))
  leader = get(leaderip, 'leader')[0]
  put(leaderip, 'dnsname/'+leader,arglist['dnsname'])
  put(leaderip, 'dnssearch/'+leader,arglist['dnssearch'])
  if arglist['dnsname'] == '_1':
   # unset: every node's key on the leader's etcd at once (each node also writes its own keys when it runs the sync)
   for hkey in get(leaderip, 'dnsname', '--prefix'):
    if isinstance(hkey, tuple) and str(hkey[0]).startswith('dnsname/'):
     put(leaderip, hkey[0], '_1')
     put(leaderip, 'dnssearch/'+str(hkey[0]).split('/', 1)[1], '_1')
  dels(leaderip, 'sync', 'dns_')
  put(leaderip, 'sync/dns/HostManualconfigDNS'+'_'+arglist['dnsname']+'_'+arglist['dnssearch'].replace(' ',',')+'/request','dns_'+stampi)
  logmsg.sendlog('HostManual1su13','info',arglist['user'],oldargname, oldargsearch.replace(' ',','), arglist['dnsname'],arglist['dnssearch'].replace(' ',','))
  queuethis('Hostconfig_dns','finish',arglist['user'])
 
########### changing gateway  ###############
 if 'gw' in arglist:
  queuethis('Hostconfig_gw','running',arglist['user'])
  oldarg = str(get(leaderip, 'gw/'+myhost)[0])
  logmsg.sendlog('HostManual1st11','info',arglist['user'],oldarg, arglist['gw'])
  leader = get(leaderip, 'leader')[0]
  put(leaderip, 'gw/'+leader,arglist['gw'])
  dels(leaderip, 'sync', 'gw_')
  put(leaderip, 'sync/gw/HostManualconfigGW_'+'_'+arglist['gw']+'/request','gw_'+stampi)
  logmsg.sendlog('HostManual1su11','info',arglist['user'],oldarg, arglist['gw'])
  queuethis('Hostconfig_gw','finish',arglist['user'])
 ############# changing configured  ###############
 if 'configured' in arglist:
  print('chaning configured status')
  queuethis('Hostconfig_cf','running',arglist['user'])
  if 'yes' in arglist['configured']:
   logmsg.sendlog('HostManual1st12','info',arglist['user'])
  else:
   logmsg.sendlog('HostManual2st12','info',arglist['user'])
  put(leaderip, 'configured/'+arglist['name'],arglist['configured'])
  dels(leaderip, 'sync/cf', 'confiugred_'+arglist['name'])
  put(leaderip, 'sync/cf/HostManualconfigCF_'+'_'+arglist['name']+'/request','configured_'+arglist['name']+'_'+stampi)
  if 'yes' in arglist['configured']:
   logmsg.sendlog('HostManual1su12','info',arglist['user'])
  else:
   logmsg.sendlog('HostManual2su12','info',arglist['user'])
  queuethis('LocalManualConfig.py','stop',bargs[-1])
 ########## changing box address ###############
 if 'ipaddr' in arglist:
  print('changin the ipaddress of the node')
  queuethis('Hostconfig_ip','running',arglist['user'])
  oldipaddr = str(get(leaderip, 'ipaddr/'+arglist['name'])[0])
  # reachable address of the target right now, read before ActivePartners is rewritten below
  try:
   curip = str(get(leaderip, 'ActivePartners/'+arglist['name'])[0])
  except:
   curip = ''
  if not curip or '.' not in curip or '_1' in curip:
   # Node hasn't joined the cluster yet, so it has no ActivePartners entry.
   # Fall back to the address discovery last saw it reachable at, so the
   # push below still reaches it instead of being silently skipped.
   # The discovery cache can be transiently empty right when this runs
   # (e.g. a scan just cleared it and hasn't repopulated yet), so retry
   # briefly instead of a single one-shot check.
   curip = ''
   for _ in range(5):
    try:
     candidate = str(get(leaderip, 'possible/'+arglist['name'])[0])
    except:
     candidate = ''
    if candidate and '.' in candidate and '_1' not in candidate:
     curip = candidate
     break
    sleep(1)
  logmsg.sendlog('HostManual1st6','info',arglist['user'],str(oldipaddr),arglist['ipaddr']+'/'+arglist['ipaddrsubnet'])
  put(leaderip, 'ipaddr/'+arglist['name'],arglist['ipaddr']+'/'+arglist['ipaddrsubnet'])
  dels(leaderip, 'sync', 'ActivePartners_'+arglist['name'])
  dels(leaderip, 'ActivePartners/'+arglist['name'])
  cmdline = '/TopStor/promserver.sh '+leaderip
  subprocess.run(cmdline.split(),stdout=subprocess.PIPE)
  put(leaderip, 'ActivePartners/'+arglist['name'],arglist['ipaddr'])
  dels(leaderip, 'sync', 'ipaddr_'+arglist['name'])
  if 'cluster' not in arglist:
    put(leaderip, 'sync/ipaddr/HostManualconfigIPADDR_'+'_'+arglist['name']+'/request','ipaddr_'+arglist['name']+'_'+stampi)
  else:
    put(leaderip, 'sync/cluip/HostManualconfigCLUIP_'+'_'+arglist['name']+'/request','ipaddr_'+arglist['name']+'_'+stampi)
    
  put(leaderip, 'sync/ipaddr/Add_ActivePartners_'+arglist['name']+'_'+arglist['ipaddr'].replace('/','::')+'/request','ActivePartners_'+arglist['name']+'_'+stampi)

  put(leaderip, 'sync/ipaddr/Add_ActivePartners_'+arglist['name']+'_'+arglist['ipaddr'].replace('/','::')+'/request/'+leader,'ActivePartners_'+arglist['name']+'_'+stampi)
  logmsg.sendlog('HostManual1su6','info',arglist['user'], str(oldipaddr),arglist['ipaddr']+'/'+arglist['ipaddrsubnet'])
  # A node that has not joined the cluster yet is not polling the leader's etcd,
  # so the sync/ request above never reaches it. Deliver the change to the node
  # directly at the address it is reachable on right now.
  if curip and '.' in curip and '_1' not in curip:
   try:
    put(curip, 'ipaddr/'+arglist['name'], arglist['ipaddr']+'/'+arglist['ipaddrsubnet'])
   except:
    pass
   try:
    # Pass the real leaderip along explicitly: a node that hasn't joined the
    # cluster yet runs its own standalone etcd where it is trivially "the
    # leader" of nothing, so HostManualconfigIPADDR's own local leaderip
    # lookup resolves to a bogus self-referential value on that node. Giving
    # it the correct leaderip here lets it query the real cluster etcd.
    sendhost(curip, str({'req': 'Pumpthis', 'reply': ['/TopStor/HostManualconfigIPADDR', arglist['name'], curip, leaderip]}), 'recvreply', myhost)
   except:
    pass
  queuethis('Hostconfig_ip','finish',arglist['user'])
######################################
 queuethis('Hostconfig','finish',nosecrets(arglist))
 return 1


def manage_port_assignments(leaderip, node_ip, assignments, stampi, myhost):
    print(f"Managing port assignments for node: {node_ip}")
    queuethis('manage_port_assignments', 'running', assignments)
    
    bond_types = ['nmports', 'cmports', 'dports', 'iports']

    # Read all existing bonds for this host
    all_node_bonds_raw = get(leaderip, f'bond/{myhost}/', f'--prefix')
    
    # Map each port to its bond key for easy lookup
    # Example: {'enp0s8': 'bond/myhost/nmports/10.11.11.123'}
    port_to_bond_map = {}
    for key, val in all_node_bonds_raw:
        if key.endswith(node_ip):
            ports = val.split('/')
            for port in ports:
                if port:
                    port_to_bond_map[port] = key

    for bond_type in bond_types:
        if bond_type not in assignments:
            continue

        #new_bond_key = f"bond/{myhost}/{bond_type}/{node_ip}"
        new_bond_key = f"bond/{bond_type}"
        new_ports = set(p for p in assignments[bond_type].split(',') if p)

        for port in new_ports:
            if port in port_to_bond_map and port_to_bond_map[port] != new_bond_key:
                old_bond_key = port_to_bond_map[port]
                print(f"Port {port} is being moved from {old_bond_key} to {new_bond_key}")
                
                old_ports_raw = get(leaderip, old_bond_key)[0]
                if old_ports_raw:
                    old_ports = set(old_ports_raw.split('/'))
                    old_ports.discard(port)
                    
                    if old_ports:
                        put(leaderip, old_bond_key, '/'.join(sorted(list(old_ports))))
                    else:
                        dels(leaderip, old_bond_key)

        if new_ports:
            new_value = '/'.join(sorted(list(new_ports)))
            print(f"Putting key: {new_bond_key} with value: {new_value}")
            put(leaderip, new_bond_key, new_value)
        else:
            print(f"No ports for {new_bond_key}, deleting key.")
            dels(leaderip, new_bond_key)

    queuethis('manage_port_assignments', 'finish', assignments)
    put(leaderip, f'sync/bond/UpdatePortBonds/request', f'bond_{stampi}')


if __name__=='__main__':
 leaderip = sys.argv[1]
 leader = get(leaderip, 'leader')[0]
 leaderip = get(leaderip, 'leaderip')[0]
 myhost = leader
 #arg = {'username': 'admin', 'password': 'YousefNadody', 'token': '4f3223c155ca50d13ae975ea18e930bc', 'response': 'admin', 'user': 'admin'}
 arg = {'dnsname': '10.11.11.11', 'dnssearch': 'qstor.com', 'id': '0', 'user': 'admin', 'name': 'dhcp14895', 'token': 'e9b77595837168e6f0ce77f6cbc8137e', 'response': 'admin'}
 arg = {'alias': 'Repli_1', 'ipaddr': '10.11.11.245', 'ipaddrsubnet': '24', 'cluster': '10.11.11.249/24', 'tz': 'Kuwait%(GMT+03!00)_Kuwait^_Riyadh^_Baghdad', 'id': '0', 'user': 'admin', 'name': 'dhcp28109', 'token': '73616fae666891c5f420f63c6317b1ba', 'response': 'admin'}
 arg={'alias': 'node_2', 'id': '0', 'user': 'admin', 'name': 'dhcp141762', 'token': '7aaffece0d6602393b42b5ef34164c8b', 'response': 'admin'}
 arg={'cluster': '10.11.11.252/24', 'id': '0', 'user': 'admin', 'name': 'dhcp207722', 'token': '2f9124d029074800677590f565c7cb5a', 'response': 'admin'}
 arg={'ipaddr': '10.11.11.240', 'ipaddrsubnet': '24', 'id': '0', 'user': 'admin', 'name': 'dhcp207722', 'token': 'c20580a16e1c42a2d63f68719ab40ea9', 'response': 'admin'}
 arg={'ipaddr': '10.11.11.240', 'ipaddrsubnet': '24', 'id': '0', 'user': 'admin', 'name': 'dhcp207722', 'token': '9df4c7384591ccb9e699d0c4ec4321ac', 'response': 'admin'}
 arg={'ipaddr': '10.11.11.241', 'ipaddrsubnet': '24', 'id': '0', 'user': 'admin', 'name': 'dhcp250171', 'token': '869927c8ed2149878087f60124fe148a', 'response': 'admin'}
 arg={'username': 'rezo', 'password': '111', 'user': 'admin'}
 arg={'alias': 'node_2', 'ipaddr': '10.11.11.102', 'ipaddrsubnet': '24', 'cluster': '10.11.11.100/24', 'tz': 'Kuwait%(GMT+03!00)_Kuwait^_Riyadh^_Baghdad', 'id': '0', 'user': 'admin', 'name': 'dhcp142412', 'token': '19cafd4f6fac19f9dfe4ef8f03ee8375', 'response': 'admin'}
 arg={'username': 'user1', 'password': '15dlksdkdj34', 'user': 'admin'}
 config(leader, leaderip, myhost, arg)

#{'cluster': '10.11.11.250/24', 'tz': 'Kuwait%(GMT+03!00)_Kuwait^_Riyadh^_Baghdad', 'id': '0', 'user': 'admin', 'name': 'dhcp32570', 'token': '501ef1257322d1814125b1e16af95aa9', 'response': 'admin'}
