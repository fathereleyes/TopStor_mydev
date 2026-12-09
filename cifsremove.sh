#!/bin/sh
cd /TopStor
export ETCDCTL_API=3
enpdev='enp0s8'
leaderip=`echo $@ | awk '{print $1}'`
pool=`echo $@ | awk '{print $2}'`
vol=`echo $@ | awk '{print $3}'`
volip=`echo $@ | awk '{print $4}'`
vtype=`echo $@ | awk '{print $5}'`
phase=`echo $@ | awk '{print $NF}'`   # container | records (VolumeDelete*: the dataset is destroyed between them); else both
case $phase in container|records) ;; *) phase=both;; esac
echo $@ > /root/`basename "$0"`
lastshare=''

# the share container is handled first (removed, or rebuilt with the remaining shares), the etcd bookkeeping after it; the
# delete scripts run the two phases separately and destroy the dataset in between (test 646 step 6). The volume's cron lines are dropped by the delete
# scripts after SnapShotPeriodDelete (crondelete here left SnapShotPeriodDelete no line to find, so the etcd periods stayed,
# and an address change through VolumefixChangeCIFS must not drop the volume's schedules).
if [ $phase != records ]; then
rm -rf /TopStordata/smb.${volip}.new
echo vol = $vol
/TopStor/delblock.py start${vol}_only stop${vol}_only /TopStordata/smb.$volip  ;
rm -rf /TopStordata/smb.$vol
rm -rf /$pool/smb.$vol
rm -rf /TopStordata/tempsmb.$volip
rm -rf /TopStordata/smb.$volip
cat /TopStordata/smb.${volip}.new
cat /TopStordata/smb.${volip}.new > /TopStordata/smb.${volip}
# the share container of this address: its exact name (<type>-<address>). `docker ps | grep $volip` also matched another
# address that starts with this one (10.11.11.15 in CIFS-10.11.11.156); the type argument is not always the container's
# prefix (VolumefixChangeCIFS passes "cifs" for CIFS and HOME shares).
resname=`docker ps -a --format '{{.Names}}' | awk -v ip="-$volip" 'length($0)>length(ip) && substr($0,length($0)-length(ip)+1)==ip' | head -1`
[ -n "$resname" ] || resname=$vtype'-'$volip
ctype=${resname%-$volip}
cat /TopStordata/smb.$volip | grep start | grep only
if [ $? -ne 0 ]
then 
  docker  rm -f $resname 
  lastshare=1
  rm -rf /TopStordata/smb.$volip;
else
 # other shares stay on this address (test 643 step 3): rebuild the container ONCE, right away, through the create path
 # (cifs.sh: same image, address, smb.conf binds) with the remaining shares only, so the deleted dataset is no longer
 # bind-mounted (zfs destroy follows) and the others are back within seconds. The old hand-made `docker run` used an
 # unset $ipaddr and the image 10.11.11.124:5000/smb: it always failed and the address stayed down until VolumeCheck.
 mounts=`grep SUMMARY /TopStordata/smb.$volip | awk '{print $4}' | awk -F'/' 'NF>1 {printf "-v/%s/%s:/%s/%s:rw", $1,$2,$1,$2}'`
 ipsubnet=`grep SUMMARY /TopStordata/smb.$volip | awk '{print $4}' | head -1 | awk -F'/' '{print $(NF-1)}'`
 echo $ipsubnet | grep -q '^[0-9][0-9]*$' || ipsubnet=24
 echo mounts=$mounts subnet=$ipsubnet container=$resname
 echo $ctype | grep -q '_'
 if [ $? -eq 0 ];
 then
  # domain member container: cifs.sh needs the domain join arguments, VolumeCheck (cifs.py) rebuilds it
  docker rm -f $resname
 else
  cp /TopStor/VolumeCIFSupdate.sh /etc/
  /TopStor/cifs.sh $resname $mounts $volip $ipsubnet $ctype > /root/cifsremoverun.log 2>&1
 fi
fi
fi
if [ $phase != container ]; then
# records phase alone: the container phase removed smb.<ip> with the last share of the address
[ $phase = records ] && [ ! -f /TopStordata/smb.$volip ] && lastshare=1
docker exec etcdclient /TopStor/logqueue.py `basename "$0"` running $userreq
/TopStor/etcddel.py $leaderip vol $vol
/TopStor/etcddel.py $leaderip replivol $vol
/TopStor/etcddel.py $leaderip size $vol 
#/TopStor/deltolocal.py size $vol 
#/TopStor/deltolocal.py vol $vol 
if [ -n "$lastshare" ]; then
 # the last share of the address: drop just this address. The profile keeps it with its prefix (a.b.c.d/24; "-ipv4.addresses
 # a.b.c.d" = /32 removed nothing, test 643 step 5); live it is deleted from the device that holds it. `nmcli conn up cmynode`
 # took bond0 down and up for this (test 646: cut the node's other addresses and iSCSI).
 for addr in `nmcli -g ipv4.addresses conn show cmynode | tr ',' ' '`; do
  [ "${addr%/*}" = "$volip" ] && nmcli conn mod cmynode -ipv4.addresses $addr
 done
 ip -o -4 addr show | awk -v a="$volip" '{split($4,p,"/"); if (p[1]==a) print $2, $4}' | while read dev cidr; do
  echo ip addr del $cidr dev ${dev%@*}
  ip addr del $cidr dev ${dev%@*}
 done
fi
 docker exec etcdclient /TopStor/logqueue.py `basename "$0"` finish $userreq
fi
