#!/system/bin/sh
# Run a script as the Termux user with the Termux environment. Usage (root): sh tx.sh /path/script.sh [args]
U=$(stat -c %u /data/data/com.termux)
# primary group = the app's own (dpkg needs it); 3003 = inet (network sockets)
exec su -g $U -G $U -G 3003 $U -c "/data/data/com.termux/files/usr/bin/env -i PREFIX=/data/data/com.termux/files/usr HOME=/data/data/com.termux/files/home TMPDIR=/data/data/com.termux/files/usr/tmp LANG=en_US.UTF-8 TERM=xterm PATH=/data/data/com.termux/files/usr/bin LD_PRELOAD=/data/data/com.termux/files/usr/lib/libtermux-exec.so /data/data/com.termux/files/usr/bin/bash $*"
