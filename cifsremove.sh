#!/bin/sh
cd /TopStor
export ETCDCTL_API=3
enpdev='enp0s8'
leaderip=`echo $@ | awk '{print $1}'`
pool=`echo $@ | awk '{print $2}'`
vol=`echo $@ | awk '{print $3}'`
volip=`echo $@ | awk '{print $4}'`
vtype=`echo $@ | awk '{print $5}'`
echo $@ > /root/`basename "$0"`

docker exec etcdclient /TopStor/logqueue.py `basename "$0"` running $userreq
/TopStor/etcddel.py $leaderip vol $vol
/TopStor/etcddel.py $leaderip replivol $vol
/TopStor/etcddel.py $leaderip size $vol 
#/TopStor/deltolocal.py size $vol 
#/TopStor/deltolocal.py vol $vol 
/TopStor/crondelete $vol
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
  # the profile keeps the address with its prefix (a.b.c.d/24); "-ipv4.addresses a.b.c.d" (= /32) removed nothing and the
  # address stayed on the node after its last share was deleted (test 643 step 5)
  for addr in `nmcli -g ipv4.addresses conn show cmynode | tr ',' ' '`; do
   [ "${addr%/*}" = "$volip" ] && nmcli conn mod cmynode -ipv4.addresses $addr
  done
  nmcli conn up cmynode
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
/TopStor/etcddel.py $leaderip vol $vol
/TopStor/etcddel.py $leaderip replivol $vol
 docker exec etcdclient /TopStor/logqueue.py `basename "$0"` finish $userreq
