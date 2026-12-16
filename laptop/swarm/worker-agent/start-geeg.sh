#!/data/data/com.termux/files/usr/bin/sh
# Termux:Boot start script (~/.termux/boot/start-geeg, also ~/geeg/start-geeg.sh).
# sshd on 127.0.0.1:8022 only (reached from the laptop through adb forward), key-only; then the agent.
# Off switch for the agent: touch ~/geeg/agent.disable
C=$PREFIX/etc/ssh/sshd_config
grep -q "^# geeg" $C 2>/dev/null || printf '\n# geeg: USB only, keys only\nListenAddress 127.0.0.1\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n' >> $C
(timeout 10 termux-wake-lock >/dev/null 2>&1 &)
pgrep -x sshd >/dev/null || sshd
[ -f ~/geeg/agent.disable ] && exit 0
pgrep -f "geeg/agent.py" >/dev/null || nohup python ~/geeg/agent.py >> ~/geeg/agent.log 2>&1 </dev/null &
