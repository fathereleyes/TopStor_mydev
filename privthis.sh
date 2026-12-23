#!/bin/sh
export ETCDCTL_API=3
cd /TopStor
userpriv='/var/www/html/des20/Data/userpriv.txt';
userreq=` echo $@ | awk '{print $2}'`;
modpriv=` echo $@ | awk '{print $1}'`;
superuser='admin';
sysuser='system';
if [[ $sysuser == $userreq || $superuser == $userreq ]];
then
  echo true;
else
 # QSD5.344: the exact flag '<priv>-true' among the flag fields (<uid>:<gid>:/<pool>/<user>/<size>/<flags...>), as in
 # fapi.has_privilege: the text was searched in the whole record, so a user NAMED like a flag had it
 docker exec etcdclient /TopStor/etcdgetlocal.py usersinfo/$userreq | awk -F'/' -v flag="$modpriv-true" '{ for (i=5; i<=NF; i++) if ($i == flag) ok=1 } END { print ok ? "true" : "false" }'
fi
