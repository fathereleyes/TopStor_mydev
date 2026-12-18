#!/bin/bash
# flaskdns.sh <etcdip> <host>
# QSD5.335 (test 673 step 2): give the API container (flask) the cluster DNS server that Running Nodes stored for <host>
# (etcd dnsname/<host>, dnssearch/<host> at <etcdip>).  Run on the node that runs flask (the leader): by
# HostManualconfigDNS after a DNS save, and by docker_setup*.sh / docker_primary.sh / bybyleader.sh right after flask
# is started (so a node that takes the cluster over shows the same resolver order).
#  - flask has its own resolver file /root/gitrepo/flaskresolv.conf (etcd, httpd, etcdclient ... keep the shared
#    /root/gitrepo/resolv.conf with 'nameserver 10.11.12.7' only).
#  - DNS set:   nameserver <dns> FIRST, then 10.11.12.7, and 'search <domains>'.  The cluster DNS (an AD DC) answers
#               internal names like 'etcd' with "no record", and the resolver does not ask the second server after such
#               an answer, so the internal names flask uses (fapi talks to http://etcd:2379) are pinned in flask's
#               /etc/hosts first: every container on flask's docker network and the names of /root/gitrepo/dnshosts.
#  - DNS unset (_1 or empty): 'nameserver 10.11.12.7' only and the pinned block is removed.
# Files mounted into a running container are rewritten in place (cat >), never replaced (sed -i / mv give a new inode
# the container does not see).  A flask container started before QSD5.335 mounts the shared file: when a DNS is to be
# set it is started again once with the same image, network, ports and mounts, but its own resolver file (this logs
# the UI users out, like any restart of fapi; fapilooper.sh starts fapi in the new container within 2 s).
etcdip="$1"
host="$2"
flaskresolv='/root/gitrepo/flaskresolv.conf'
mark='# topstor internal names (cluster DNS set, flaskdns.sh)'
cd /TopStor/
[ -n "$etcdip" ] && [ -n "$host" ] || { echo usage: flaskdns.sh etcdip host; exit 1; }
# etcdget.py prints _1 for a missing key AND for an etcd it cannot reach: do nothing when etcd does not answer
leadercheck=`./etcdget.py $etcdip leader 2>/dev/null`
if [ -z "$leadercheck" ] || [ "$leadercheck" = "_1" ]; then
	echo flaskdns: etcd $etcdip does not answer, nothing changed
	exit 2
fi
dns=`./etcdget.py $etcdip dnsname/$host 2>/dev/null`
search=`./etcdget.py $etcdip dnssearch/$host 2>/dev/null | tr ',' ' '`
search=`echo $search`
[ ${#dns} -le 3 ] && dns=''
[ ${#search} -le 3 ] && search=''

touch $flaskresolv
if [ "`docker inspect -f '{{.State.Running}}' flask 2>/dev/null`" != "true" ]; then
	# no API container on this node (a member): only the file, which a later flask start mounts
	if [ -n "$dns" ]; then
		{ echo nameserver $dns; echo nameserver 10.11.12.7; [ -n "$search" ] && echo search $search; } > $flaskresolv
	else
		echo nameserver 10.11.12.7 > $flaskresolv
	fi
	echo flaskdns: no flask container, $flaskresolv written
	exit 0
fi

mountsrc=`docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/resolv.conf"}}{{.Source}}{{end}}{{end}}' flask`
if [ -n "$dns" ] && [ "$mountsrc" != "$flaskresolv" ]; then
	echo flaskdns: flask mounts $mountsrc, starting it again with $flaskresolv
	echo nameserver 10.11.12.7 > $flaskresolv
	fimage=`docker inspect -f '{{.Config.Image}}' flask`
	fhostname=`docker inspect -f '{{.Config.Hostname}}' flask`
	fnet=`docker inspect -f '{{.HostConfig.NetworkMode}}' flask`
	fports=`docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{range $b}}-p {{.HostIp}}:{{.HostPort}}:{{$p}} {{end}}{{end}}' flask`
	fbinds=''
	for b in `docker inspect -f '{{range .HostConfig.Binds}}{{.}} {{end}}' flask`; do
		case "$b" in
			*:/etc/resolv.conf|*:/etc/resolv.conf:*) fbinds="$fbinds -v $flaskresolv:/etc/resolv.conf" ;;
			*) fbinds="$fbinds -v $b" ;;
		esac
	done
	echo "$fbinds" | grep -q "$flaskresolv" || fbinds="$fbinds -v $flaskresolv:/etc/resolv.conf"
	if [ -z "$fimage" ] || [ -z "$fnet" ] || [ -z "$fports" ]; then
		echo flaskdns: cannot read the flask container settings, flask left as it is
		exit 3
	fi
	docker rm -f flask >/dev/null 2>&1
	docker run -itd --rm --name flask --hostname $fhostname $fbinds --net $fnet $fports $fimage >/dev/null
	pgrep -f /pace/fapilooper.sh >/dev/null || { setsid nohup /pace/fapilooper.sh >/dev/null 2>&1 </dev/null & }
fi

hostsfile=`docker inspect -f '{{.HostsPath}}' flask`
if [ -z "$hostsfile" ] || [ ! -f "$hostsfile" ]; then
	echo flaskdns: flask has no hosts file, nothing changed
	exit 3
fi
# flask's hosts file without an earlier pinned block (everything from the marker on is ours)
basehosts=`awk -v m="$mark" '$0 == m {exit} {print}' "$hostsfile"`
if [ -n "$dns" ]; then
	fnet=`docker inspect -f '{{.HostConfig.NetworkMode}}' flask`
	pinned=`docker network inspect $fnet -f '{{range .Containers}}{{.IPv4Address}} {{.Name}}{{println}}{{end}}' 2>/dev/null | sed 's|/[0-9]*||' | awk 'NF == 2'`
	dnshosts=`grep -v '^[[:space:]]*#' /root/gitrepo/dnshosts 2>/dev/null | awk '$1 ~ /^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/ && $1 != "127.0.0.1"'`
	if ! echo "$pinned" | grep -qw etcd; then
		# no etcd container on flask's network: keep 10.11.12.7 first, the API needs etcd more than the cluster DNS
		echo flaskdns: etcd not found on $fnet, cluster DNS not put first
		echo nameserver 10.11.12.7 > $flaskresolv
		exit 4
	fi
	{ echo "$basehosts"; echo "$mark"; echo "$pinned"; echo "$dnshosts"; } > "$hostsfile"
	{ echo nameserver $dns; echo nameserver 10.11.12.7; [ -n "$search" ] && echo search $search; } > $flaskresolv
	echo flaskdns: flask resolver: $dns first, search \"$search\", `echo "$pinned" | wc -l` names pinned
else
	echo nameserver 10.11.12.7 > $flaskresolv
	echo "$basehosts" > "$hostsfile"
	echo flaskdns: flask resolver back to 10.11.12.7
fi
exit 0
