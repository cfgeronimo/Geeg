#!/system/bin/sh
# Magisk service.d: start the Termux worker agent and sshd after boot. Termux:Boot is not enough on its
# own: OnePlus blocks Termux autostart after a low-memory kill. Off switch: touch ~/geeg/agent.disable
# (start-geeg.sh then starts sshd only). Undo: rm /data/adb/service.d/geeg-agent.sh
(
  until [ "$(getprop sys.boot_completed)" = 1 ]; do sleep 5; done
  sleep 60
  H=/data/data/com.termux/files/home
  [ -f /data/geeg/tx.sh ] && [ -f $H/geeg/start-geeg.sh ] && sh /data/geeg/tx.sh $H/geeg/start-geeg.sh
) </dev/null >/dev/null 2>&1 &
