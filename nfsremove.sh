#!/bin/sh
cd /TopStor
export ETCDCTL_API=3
enpdev='enp0s8'
leaderip=`echo $@ | awk '{print $1}'`
pool=`echo $@ | awk '{print $2}'`
vol=`echo $@ | awk '{print $3}'`
volip=`echo $@ | awk '{print $4}'`
volsubnet=`echo $@ | awk '{print $5}'`
vtype=`echo $@ | awk '{print $6}'`
ipuse=`echo $@ | awk '{print $7}'`   # shared: other volumes stay on this address (VolumeDeleteNFS)
echo $@ > /root/`basename "$0"`
echo $volip | grep -q '^[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*$' || volip=''

# the share container first (VolumeDeleteNFS already removed it; a direct call must not leave it serving)
resname=''
if [ -n "$volip" ]; then
 resname=`docker ps -a --format '{{.Names}}' | awk -v ip="-$volip" 'length($0)>length(ip) && substr($0,length($0)-length(ip)+1)==ip' | head -1`
 [ -n "$resname" ] && docker rm -f $resname
fi
docker exec etcdclient /TopStor/logqueue.py `basename "$0"` running $userreq
/TopStor/etcddel.py $leaderip vol $vol
/TopStor/etcddel.py $leaderip replivol $vol
/TopStor/etcddel.py $leaderip size $vol 
/TopStor/etcddel.py $leaderip tenant $vol 
#/TopStor/deltolocal.py size $vol 
#/TopStor/deltolocal.py vol $vol 
# the volume's cron lines: VolumeDeleteNFS (crondelete after SnapShotPeriodDelete, once the dataset is gone)
rm -rf /TopStordata/exports.${volip}.new
rm -rf /TopStor/exports.${vol}
rm -rf /$pool/exports.${vol}
echo vol = $vol
echo rm -rf /$pool/user_$vol
rm -rf /$pool/user_$vol
rm -rf /$pool/group_$vol
# the last volume of the address: drop just this address, from the profile (its entry with the stored prefix, so it does not
# come back) and live from the device that holds it. `nmcli conn up cmynode` took bond0 down and up for this (test 646:
# 3 s, cut the node's other addresses and iSCSI).
if [ -n "$volip" ] && [ "$ipuse" != 'shared' ]; then
 for addr in `nmcli -g ipv4.addresses conn show cmynode | tr ',' ' '`; do
  [ "${addr%/*}" = "$volip" ] && echo nmcli conn mod cmynode -ipv4.addresses $addr && nmcli conn mod cmynode -ipv4.addresses $addr
 done
 ip -o -4 addr show | awk -v a="$volip" '{split($4,p,"/"); if (p[1]==a) print $2, $4}' | while read dev cidr; do
  echo ip addr del $cidr dev ${dev%@*}
  ip addr del $cidr dev ${dev%@*}
 done
fi
#/pace/VolumeCheck.py $leaderip `hostname`
docker exec etcdclient /TopStor/logqueue.py `basename "$0"` finish $userreq
