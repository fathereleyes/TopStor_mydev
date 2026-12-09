#!/bin/sh
# nameinuse.sh <etcd> <volumes|usersinfo|usersigroup> <name>
# rc 0 when <name> is already used, rc 1 when it is free.
#  volumes:     a volume key is volumes/<type>/<host>/<pool>/<name>_<digits>; its short name is the last key component
#               without that numeric suffix (only a trailing _<digits>, so q048_1x_<id> is q048_1x).
#  usersinfo,   the key is <prefix>/<name>.
#  usersigroup:
# The compare is exact, fixed-string and case-sensitive: no substring or regex match over whole etcd lines (test 647:
# "grep -w q048v" never matched q048v_<id>, and "grep q048" matched it). fapi.py is_unique_name uses the same rule.
etcd=$1
prefix=$2
name=$3
[ -n "$etcd" ] && [ -n "$prefix" ] && [ -n "$name" ] || exit 1
keys=`/pace/etcdget.py $etcd $prefix --prefix | awk -F"'" '{print $2}' | grep "^$prefix/"`
if [ "$prefix" = "volumes" ]
then
	echo "$keys" | awk -F'/' '{print $NF}' | sed 's/_[0-9][0-9]*$//' | grep -qxF -- "$name"
else
	echo "$keys" | awk -F'/' '{print $2}' | grep -qxF -- "$name"
fi
