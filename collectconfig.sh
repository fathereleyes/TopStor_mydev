#!/bin/bash
cd /TopStor
rm -rf /TopStordata/*.zip
# bounded <seconds> <command...>: its output, or a note when it does not end in time. A zpool/zfs command on a suspended pool sleeps
# in the kernel and cannot be killed ('timeout' would wait for it), so it is left behind and the collection goes on.
bounded() {
	secs=$1; shift
	out=`mktemp /tmp/collectconfig.XXXXXX`
	"$@" >$out 2>&1 </dev/null &
	pid=$!
	for ((i=0; i<secs*5; i++)); do
		[ -d /proc/$pid ] || break
		grep -q '^State:.Z' /proc/$pid/status 2>/dev/null && break
		sleep 0.2
	done
	cat $out
	if [ -d /proc/$pid ] && ! grep -q '^State:.Z' /proc/$pid/status 2>/dev/null; then
		kill -9 $pid 2>/dev/null; disown $pid 2>/dev/null
		echo "no answer from '$*' in $secs s (pool suspended?)"
	fi
	rm -f $out
}
leader=$(/usr/bin/docker exec etcdclient /TopStor/etcdgetlocal.py leader)
leaderip=`docker exec etcdclient /TopStor/etcdgetlocal.py leaderip`
myhost=`docker exec etcdclient /TopStor/etcdgetlocal.py clusternode`
myhostip=`docker exec etcdclient /TopStor/etcdgetlocal.py clusternodeip`
echo $leader | grep $myhost
if [ $? -eq 0 ];
then
	etcdip=$leaderip
else
	etcdip=$myhostip
fi
echo '############################################################################################################################################'
echo node identities
echo myhost = $myhost
echo myhost ip = $myhostip
echo leader  = $leader 
echo clusterip = $leaderip
echo system version = `git show | grep commit`
echo '############################################################################################################################################'
echo Running containers
docker ps
echo '############################################################################################################################################'
echo Found disks
lsscsi -is | grep LIO
echo '############################################################################################################################################'
echo Found iscsi sessions in other nodes:
/pace/iscsirefresh.sh $etcdip `hostname`
echo '############################################################################################################################################'
echo Presented Luns to other nodes:
targetcli ls
echo '############################################################################################################################################'
echo Running local pools
bounded 15 zpool status
echo '############################################################################################################################################'
echo Not imported pools
bounded 30 zpool import
echo '############################################################################################################################################'
echo Running local Volumes
bounded 15 zfs list -oname,used,avail,refer,creation
echo '############################################################################################################################################'
echo Running snapshots 
bounded 15 zfs list -t snapshot -oname,creation,used
echo '############################################################################################################################################'
echo Running important services
ps -ef | egrep 'zfsping|loop|iscsiwatch'
echo '############################################################################################################################################'
echo Running system services
systemctl status --no-pager
systemctl list-units --state=failed
echo '############################################################################################################################################'
echo admin status in registry:
./etcdget.py $leaderip user admin
echo '--------'
./etcdget.py $etcdip user admin 
echo '############################################################################################################################################'
echo Active Nodes  registry:
./etcdget.py $leaderip Active --prefix
echo '--------'
./etcdget.py $etcdip Active --prefix
echo '############################################################################################################################################'
echo Known running Nodes in the registry registry:
./etcdget.py $leaderip ready  --prefix
echo '--------'
./etcdget.py $etcdip ready  --prefix
echo '############################################################################################################################################'
echo Users sync between nodes:
./etcdget.py $leaderip user  --prefix | wc -l
echo '--------'
./etcdget.py $etcdip user --prefix | wc -l
echo '############################################################################################################################################'
echo Groups  sync between nodes:
./etcdget.py $leaderip group  --prefix | wc -l
echo '--------'
./etcdget.py $etcdip group --prefix | wc -l
echo '############################################################################################################################################'
echo Host device registry 
./etcdget.py $leaderip host  --prefix 
echo '############################################################################################################################################'
echo Pools identified in registry:
./etcdget.py $leaderip pool  --prefix 
echo '--------'
./etcdget.py $etcdip pool  --prefix 
echo '############################################################################################################################################'
echo Volumes identified in registry:
./etcdget.py $leaderip vol  --prefix 
echo '############################################################################################################################################'
echo Replication partners
./etcdget.py $leaderip Partner --prefix
echo '--------'
./etcdget.py $etcdip Partner  --prefix 
echo '############################################################################################################################################'
echo Known Replication Partners
./etcdget.py $etcdip repli --prefix
echo '############################################################################################################################################'
echo Active Tunnels
/TopStor/activatetunnels.sh $leaderip
echo '############################################################################################################################################'
echo sync request status
/pace/etcdget.py $leaderip sync --prefix | grep -v initial 
echo '############################################################################################################################################'
echo syncing result 
/pace/checksyncs.py syncrequest $leaderip $myhost 
echo '############################################################################################################################################'
