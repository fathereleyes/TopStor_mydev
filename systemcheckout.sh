#!/usr/bin/bash
fnupdate () {
	echo '###########################################' $1
	git branch | grep $1
	if [ $? -ne 0 ];
	then
		echo something went wrong while updating $1, no such branch .... consult the devleloper
		exit
	fi
	git checkout -- *
	git rm -rf __py*
	rm -rf __py*
	git checkout $1 
	sync
	sync
	sync
}
cjobs=(`echo TopStor pace topstorweb`)
echo $@ > /root/changeversion
branch=`echo $@ | awk '{print $1}'`
userreq=`echo $@ | awk '{print $2}'`
docker exec etcdclient /TopStor/logmsg.py FWst01 info $userreq $branch

branch=$1
branchc=`echo $branch | wc -c`
if [ $branchc -le 3 ];
then
	echo no valid branch is supplied .... exiting
	exit
fi 
echo $branch | grep samebranch
if [ $? -eq 0 ];
then
	branch=`git branch | grep '*' | awk '{print $2}'`
fi
flag=1
while [ $flag -ne 0 ];
do
	rjobs=(`echo "${cjobs[@]}"`)
	echo rjobs=${rjobs[@]}
	for job in "${rjobs[@]}";
	do
 		echo $job
		cd /$job
		if [ $? -ne 0 ];
		then
			echo the directory $job is not found... exiting
			exit
		fi
		fnupdate $branch 
		cjobs=(`echo "${cjobs[@]}" | sed "s/$job//g" `)
  	done
	lencjobs=`echo $cjobs | wc -c`
	if [ $lencjobs -le 3 ];
	then
		flag=0
	fi
done
cd /Test_topstorweb
git show | grep commit
cd /Test_pace
git show | grep commit
cd /Test_TopStor
git show | grep commit
cd /TopStor
# QSD5.344: zfsping.py and the loopers of this node load the new code (refreshdisown.sh, as after a take over)
myhost=`docker exec etcdclient /TopStor/etcdgetlocal.py clusternode`
docker exec etcdclient /TopStor/etcdput.py etcd refreshdisown/$myhost yes
echo finished
docker exec etcdclient /TopStor/logmsg.py FWsu01 info $userreq $branch
