#!/bin/sh
# shareipadd.sh <ip> <prefix|netmask>  -- put a share address on this node WITHOUT `nmcli conn up cmynode`.
# cifs.sh, nfsnew.sh and iscsi.sh used to do "-ipv4.addresses, +ipv4.addresses, nmcli conn up cmynode": every `conn up`
# re-activated bond0 (about 3 s without the node ip and the cluster ip). A share create ran it 2-4 times in a few seconds,
# the member saw the leader as lost, took the cluster over and the cluster had two leaders (test 649 step 1). The remove
# side does the same since QSD5.318 (cifsremove.sh / nfsremove.sh: ip addr del + profile edit).
#  live:    ip addr add on cmynode's device, only when no device holds the address yet (+ gratuitous ARP, best effort);
#  persist: +ipv4.addresses in the cmynode profile, only when the profile has the address with no prefix match yet
#           (the profile may keep it as a.b.c.d/24 or a.b.c.d/32; both count as present).
# A re-run with the address already in place does no network work.
ipaddr=$1
ipsubnet=$2
case $ipsubnet in 255.255.255.255) ipsubnet=32;; 255.255.255.0) ipsubnet=24;; 255.255.0.0) ipsubnet=16;; 255.0.0.0) ipsubnet=8;; '') ipsubnet=24;; esac
[ -z "$ipaddr" ] && { echo "usage: $0 <ip> <prefix>"; exit 1; }
inprofile=0
for addr in `nmcli -g ipv4.addresses conn show cmynode 2>/dev/null | tr ',' ' '`; do
 [ "${addr%/*}" = "$ipaddr" ] && inprofile=1
done
if [ $inprofile -eq 0 ]; then
 echo nmcli conn mod cmynode +ipv4.addresses ${ipaddr}/$ipsubnet
 nmcli conn mod cmynode +ipv4.addresses ${ipaddr}/$ipsubnet
fi
live=`ip -o -4 addr show | awk -v a="$ipaddr" '{split($4,p,"/"); if (p[1]==a) print $2}' | head -1`
if [ -n "$live" ]; then
 echo $ipaddr is already on ${live%@*}: no network change
 exit 0
fi
dev=`nmcli -g GENERAL.DEVICES conn show cmynode 2>/dev/null | head -1`
[ -z "$dev" ] && dev=`nmcli -g connection.interface-name conn show cmynode 2>/dev/null | head -1`
[ -z "$dev" ] && dev=`ip -o -4 route get $ipaddr 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -1`
echo ip addr add ${ipaddr}/$ipsubnet dev $dev
ip addr add ${ipaddr}/$ipsubnet dev $dev
arping -U -c 2 -w 3 -I $dev -s $ipaddr $ipaddr >/dev/null 2>&1 &
exit 0
