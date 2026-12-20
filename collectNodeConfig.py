#!/usr/bin/python3
import sys, subprocess, re, zlib, json, base64, glob, os
from etcdgetpy import etcdget as get 
from etcdput import etcdput as put
from etcddel import etcddel as dels 
from time import time , sleep
from collectconfig import collectConfig
from sendhost import sendhost

readies = 0 

def postchange(hostname, hostip, request):
 global leaderip, myhost
 cmndstring = '/TopStor/collectconfig.py '+leaderip+' '+hostname+' '+request
 print('cmd is', cmndstring)
 z= cmndstring.split(' ')
 msg={'req': 'Pumpthis', 'reply':z}
 sendhost(hostip, str(msg),'recvreply',myhost)


def json_zip(j):
    j = base64.b64encode(
            zlib.compress(
                json.dumps(j).encode('utf-8')
            )
        ).decode('ascii')
    
    return j

def json_unzip(j, insist=True):
    try:
        j = zlib.decompress(base64.b64decode(j))
    except:
        raise RuntimeError("Could not decode/unzip the contents of "+j)

    try:
        j = json.loads(j)
    except:
        raise RuntimeError("Could interpret the unzipped contents of "+j)

    return j

def updateConfig(leaderip, nodeName):
    cmdline = '/TopStor/collectconfig.sh'.split()
    content = subprocess.run(cmdline,stdout=subprocess.PIPE, text=True).stdout
    print(content)
    zipped = json_zip(content)
    put(leaderip, 'getconfig/'+nodeName, zipped)

# QSD5.336 (QC test 674 step 6): the whole download must end within 3 minutes, also when a ready node does not answer
MAXWAIT = 150

def oldrequests():
    # answers that nobody fetched: of a request older than 10 minutes, or without a request id
    for row in get(leaderip, 'getconfig/', '--prefix'):
        key = str(row[0])
        request = key.split('/')[1] if key.count('/') == 2 else ''
        if key.startswith('getconfig/') and not (request.isdigit() and time() - int(request)/1000000 < 600):
            dels(leaderip, key)

def getConfig(ldrip, mynode, only='', maxwait=MAXWAIT):
    """asks every ready node (or the node `only`) for its config, waits at most maxwait seconds; returns the id of this request"""
    global leaderip,readies, myhost
    deadline = time() + maxwait
    leaderip = ldrip
    myhost = mynode
    with open('/root/collectconfig','w') as f:
        f.write(leaderip+' '+mynode)
    request = str(int(time()*1000000))
    oldrequests()
    readies = [ x for x in get(leaderip,'ready/','--prefix') if str(x[0]).startswith('ready/') ]
    asked = set()
    for ready in readies:
        readyname = ready[0].split('/')[1]
        readyip = ready[1]
        if only and readyname != only:
            continue
        try:
            postchange(readyname, readyip, request)
            asked.add(readyname)
        except Exception as e:
            print(f"Error asking {readyname} for its config: {e}")
    while time() < deadline:
        answers = set(str(x[0]).split('/')[-1] for x in get(leaderip,'getconfig/'+request+'/','--prefix'))
        if asked <= answers:
            print('all is done')
            break
        sleep(2)
    return request

def downloadConfig(ldrip, mynode, request):
    """{node: text} of the configs that the ready nodes sent for this request, also written to /TopStordata/config_<node>.txt; the files
    of earlier requests are removed. A node that did not answer (or left ready/ meanwhile) is left out, never served from an old file"""
    global leaderip, readies, myhost
    leaderip = ldrip
    myhost = mynode
    for old in glob.glob('/TopStordata/config_*.txt'):
        os.remove(old)
    configs = dict()
    readies = [ x for x in get(leaderip, 'ready/','--prefix') if str(x[0]).startswith('ready/') ]
    for ready in readies:
        noden = ready[0].split('/')[1]
        try:
            zipped = get(leaderip, 'getconfig/'+request+'/'+noden )[0]
            if zipped == '_1':
                print(f"{noden} sent no config for this request")
                continue
            unzipped = json_unzip(zipped)
            with open("/TopStordata/" + 'config_'+ noden + ".txt", "w") as file:
                file.write(unzipped)
            configs[noden] = unzipped
        except Exception as e:
            print(f"Error downloading config for {noden}: {e}")
    dels(leaderip, 'getconfig/'+request+'/', '--prefix')
    return configs

if __name__=='__main__':
    leaderip = sys.argv[1]
    myhost = sys.argv[2]
    with open('/root/collectconfig','w') as f:
        f.write(leaderip+' '+myhost)
    downloadConfig(leaderip, myhost, getConfig(leaderip, myhost))

