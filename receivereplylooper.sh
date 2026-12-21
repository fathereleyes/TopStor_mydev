#!/usr/bin/sh
# QSD5.342 (test 679 QX-080 step 1): exactly ONE topstorrecvreply.py per node (one consumer of the node's recvreply queue, so its
# commands run one at a time).
# - One looper per node: the lock is held on fd 9 for the looper's life (released when it is killed). Its children get fd 9
#   closed, so a child that outlives a killed looper never keeps the lock. A second looper waits 10 s at most, then leaves.
# - Before every start, any other /TopStor/topstorrecvreply.py is killed: this looper's own copy has ended at that point, so a
#   copy left is an orphan (ppid 1) of a killed older looper (refreshdisown.sh before QSD5.342 killed the python first; the
#   old looper restarted it after its "sleep 1" and was then killed, leaving that new python running as a 2nd consumer).
exec 9>/run/receivereplylooper.lock
if command -v flock >/dev/null 2>&1;
then
 flock -w 10 9 || { echo "another receivereplylooper.sh runs: this one ends"; exit 0; }
fi
recvpat='^[^ ]*python[0-9.]* /TopStor/topstorrecvreply\.py'
fnloop () {
cd /TopStor
if pkill -9 -f "$recvpat" 9>&- ;
then
 echo "killed a topstorrecvreply.py that was left running (orphan)"
 n=0; while [ $n -lt 20 ] && pgrep -f "$recvpat" >/dev/null 9>&- ; do sleep 0.25 9>&-; n=$((n+1)); done
fi
/TopStor/topstorrecvreply.py 9>&-
}
while true;
do
 fnloop
 sleep 1 9>&-
done
