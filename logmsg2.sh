#!/bin/sh
glog='/TopStordata/TopStorglobal.log'
dtn=`date +%s`

raw_args="$@"
dt=`echo $raw_args | awk '{print $1}'`
tm=`echo $raw_args | awk '{print $2}'`
fromhost=`echo $raw_args | awk '{print $3}'`
msg=`echo $raw_args | awk '{print $4}'`
msgtype=`echo $raw_args | awk '{print $5}'`
msguser=`echo $raw_args | awk '{print $6}'`

error_detail=""

if [ $# -lt 6 ]; then
    error_detail="incorrect format: insufficient arguments (received $#)"
elif [ -z "$msg" ]; then
    error_detail="no message code provided"
elif echo "$msg" | grep -q " "; then
    error_detail="incorrect format: message code contains spaces"
fi

if [ -n "$error_detail" ]; then
    echo "$dt $tm $fromhost error system admin LogError@@@error while logging message: $error_detail $dtn" >> $glog
    exit 1
fi

logcode=$msg'@'$dt'@'$tm'@'$fromhost
x=7; code=$msg'@@'
while [ $x -le $# ]; do
    val=`echo $raw_args | awk -v xx=$x '{print $xx}'`
    logcode=$logcode'@'$val
    code=$code'@'$val
    x=$((x+1))
done

if ! echo "$code" | grep -q "@@@"; then
    error_detail="incorrect format: missing @@@ separator in $msg"
    echo "$dt $tm $fromhost error system admin LogError@@@error while logging message: $error_detail $dtn" >> $glog
    exit 1
fi

# QSD5.340 (test 677): a row now reaches a node's file by more than one way (msg2 on the leader, the log/ sync on the members,
# the merge of a returning node or a new leader, logmerge.py): one row per date+time+host+type+user+code, under one lock.
row=`echo $dt $tm $fromhost $msgtype $msguser $code`
if command -v flock >/dev/null 2>&1 && [ -d /TopStordata ] && [ -w /TopStordata ]; then
    exec 9>>/TopStordata/.TopStorglobal.lock
    flock -w 10 9
fi
if [ -f "$glog" ] && cut -d' ' -f1-6 "$glog" | grep -qxF -- "$row"; then
    exit 0
fi
echo $row $dtn >> $glog
