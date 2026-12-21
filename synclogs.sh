#!/bin/bash
# synclogs.sh
# Usage: ./synclogs.sh <leaderip> <etcdip> <logid> <stamp>

leaderip="$1"
etcdip="$2"
logid="$3"
stamp="$4"

logdata=$(ETCDCTL_API=3 /TopStor/etcdget.py "$leaderip" "log/$logid")

if [ -z "$logdata" ] || [ "$logdata" = "_1" ]; then
    echo "[$(date)] No log data found for log/$logid on leader $leaderip"
    exit 1
fi

if [ "$etcdip" != "$leaderip" ]; then
    ETCDCTL_API=3 /pace/etcdput.py "$etcdip" "log/$logid" "$logdata" >/dev/null 2>&1
fi

# QSD5.340 (test 677 step 2): the row also goes into this node's own log file, the file info/logs and #/logs read when this
# node holds the cluster address.  Before, only the log/ key was copied and nothing read it back: after a leader change the
# new leader's file lacked every row the old leader had.  logmsg2.sh writes the row once (date+time+host+type+user+code).
# The originating node is not pre-marked as done any more (logmsg.py), so it gets its own row here too; the leader gets its
# rows by msg2 and is pre-marked, so it runs this only when that send failed.
set -f
set -- $logdata
set +f
if [ "$1" = "/TopStor/logmsg2.sh" ]; then
    shift
    /TopStor/logmsg2.sh "$@" >/dev/null 2>&1
fi

ETCDCTL_API=3 /pace/etcddel.py "$etcdip" "sync/log/$logid/request/$HOSTNAME" >/dev/null 2>&1

echo "[$(date)] Synced log/$logid from $leaderip to $etcdip"
exit 0

