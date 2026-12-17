#!/system/bin/sh
# Geeg worker tuning, applied at every boot. Installed as /data/adb/service.d/geeg-tune.sh by tune.py.
# Off switch (stays off across reboots): su -c touch /data/geeg/disable-tune ; then run /data/geeg/tune/undo.sh
# Settings: /data/geeg/tune/tune.conf (written by tune.py). Never blocks boot (detached loop).
# Does NOT touch thermal throttling, battery protection, bootloader or partitions.

G=${G:-/data/geeg}; T=${T:-$G/tune}
[ -f $G/disable-tune ] && exit 0
SWAPPINESS=""; BIGMASK=""; CORECTL_CPU=""; CORECTL_MIN=""; CHARGE=none; CHG_LOW=40; CHG_HIGH=80; NICE=-10; CLOCKS=0
[ -f $T/tune.conf ] && . $T/tune.conf

# Clocks (speed plan step A, cfg Dec 16 22:53Z: max tokens, heat ignored). CLOCKS=1 in tune.conf: while the model
# server works, the fast cores' minimum frequency is held at their maximum and the memory-bus devfreq nodes
# (cpubw, bw_hwmon, memlat, llcc, ddr, bimc; never the GPU) at their maximum; at idle the saved values come back.
# Governors are not changed. First values are saved once to $T/clocks.orig (path value per line);
# $T/clocks-restore.sh puts them back (undo.sh runs it). Off: CLOCKS=0, or touch $G/disable-tune.
# speed-begin (tested by test_speed.py; SYS and T can point elsewhere in tests)
SYS=${SYS:-/sys}
clock_nodes() {
  for c in 0 1 2 3 4 5 6 7; do
    [ -n "$BIGMASK" ] && [ $(( 0x$BIGMASK >> c & 1 )) = 1 ] || continue
    f=$SYS/devices/system/cpu/cpu$c/cpufreq; [ -w $f/scaling_min_freq ] && echo "$f/scaling_min_freq $f/cpuinfo_max_freq"
  done
  for d in $SYS/class/devfreq/*; do
    case "${d##*/}" in *kgsl*|*gpu*|*GPU*|*mincpubw*) continue ;; *cpubw*|*bw_hwmon*|*memlat*|*llcc*|*ddr*|*DDR*|*bimc*) ;; *) continue ;; esac
    [ -w $d/min_freq ] && echo "$d/min_freq $d/max_freq"
  done
  return 0
}
clocks_save() {
  [ -s $T/clocks.orig ] && return
  clock_nodes | while read n m; do echo "$n $(cat $n 2>/dev/null)"; done > $T/clocks.orig
  { echo '#!/system/bin/sh'; while read n v; do [ -n "$v" ] && echo "echo $v > $n"; done < $T/clocks.orig; } > $T/clocks-restore.sh
  chmod 700 $T/clocks-restore.sh
}
clocks_max() {
  [ "$CLOCKS" = 1 ] || return 0
  clocks_save
  clock_nodes | while read n m; do v=$(cat $m 2>/dev/null); [ -n "$v" ] && echo $v > $n 2>/dev/null; done
  echo "$(date) clocks: fast cores and memory bus held at max" >> $T/tune.log
}
clocks_restore() {
  [ "$CLOCKS" = 1 ] && [ -f $T/clocks-restore.sh ] && sh $T/clocks-restore.sh 2>/dev/null && echo "$(date) clocks: restored" >> $T/tune.log
  return 0
}
# speed-end
[ -n "$GEEG_TEST" ] && return 0 2>/dev/null

(
  LOG=$T/tune.log
  until [ "$(getprop sys.boot_completed)" = 1 ]; do sleep 5; done
  sleep 20
  echo "$(date) geeg-tune start" > $LOG
  # keep the CPU from suspending while the screen is off (a worker must answer requests)
  echo geeg > /sys/power/wake_lock 2>/dev/null
  # Doze would delay network and timers for the whole phone
  dumpsys deviceidle disable >/dev/null 2>&1
  [ -n "$SWAPPINESS" ] && echo "$SWAPPINESS" > /proc/sys/vm/swappiness
  # Qualcomm core_ctl parks big cores when idle; a parked core is dropped from llama-server's
  # affinity mask and never given back (seen on P3: mask f0 became 30). Keep the big cluster up.
  [ -n "$CORECTL_CPU" ] && echo "$CORECTL_MIN" > /sys/devices/system/cpu/cpu$CORECTL_CPU/core_ctl/min_cpus
  # Motorola: the adaptive-charge module holds the battery between these levels (it starts again under the low one)
  if [ "$CHARGE" = moto ]; then
    M=/sys/module/qpnp_adaptive_charge/parameters
    echo "$CHG_HIGH" > $M/upper_limit; echo "$((CHG_HIGH-5))" > $M/lower_limit
  fi
  # Pixels: the charger driver holds the battery between these levels itself
  if [ "$CHARGE" = pixel ]; then
    C=/sys/devices/platform/soc/soc:google,charger
    echo "$CHG_HIGH" > $C/charge_stop_level; echo "$CHG_LOW" > $C/charge_start_level
  fi
  echo "$(date) applied: wake_lock, deviceidle off, swappiness=$SWAPPINESS, core_ctl cpu$CORECTL_CPU min=$CORECTL_MIN, charge=$CHARGE" >> $LOG
  # Idle/work profile (cfg 10:41Z: ready to work, low draw until work comes). Once a second the model server's own
  # CPU time is read; when it moves, "work": the big cluster is held online (CORECTL_MIN) and the server re-pinned at
  # once; after IDLE_AFTER s without work, "idle": core_ctl may park the big cores again (IDLE_MIN, default 0).
  # The model stays loaded, the wake lock and the guards stay as they are. Off: PROFILE=off in tune.conf.
  # Phones without core_ctl (Pixel 4) still run the loop when CLOCKS=1, so the clocks follow work and idle.
  if { [ -n "$CORECTL_CPU" ] || [ "$CLOCKS" = 1 ]; } && [ "${PROFILE:-on}" != off ]; then
    (
      CC=/dev/null; [ -n "$CORECTL_CPU" ] && CC=/sys/devices/system/cpu/cpu$CORECTL_CPU/core_ctl/min_cpus
      MODE=work; LAST=$(date +%s); PREV=0; P=""; clocks_max
      while [ ! -f $G/disable-tune ]; do
        [ -n "$P" ] && [ -d /proc/$P ] || { P=$(pgrep -f "$G/bin/llama-server" | head -1); PREV=0; }
        NOW=$(date +%s); D=0
        if [ -n "$P" ] && set -- $(cat /proc/$P/stat 2>/dev/null) && [ $# -gt 15 ]; then
          shift 13; CUR=$(($1 + $2)); D=$((CUR - PREV)); [ "$PREV" = 0 ] && D=0; PREV=$CUR
        fi
        if [ "$D" -ge "${WORK_TICKS:-5}" ]; then
          LAST=$NOW
          if [ "$MODE" != work ]; then
            echo "$CORECTL_MIN" > $CC; MODE=work; clocks_max
            [ -n "$BIGMASK" ] && for t in /proc/$P/task/*; do taskset -p $BIGMASK ${t##*/} >/dev/null 2>&1; done
            echo "$(date) profile work (server cpu $D ticks/s)" >> $LOG
          elif [ -n "$BIGMASK" ] && ! taskset -p $P 2>/dev/null | grep -q "mask: $BIGMASK\$"; then
            for t in /proc/$P/task/*; do taskset -p $BIGMASK ${t##*/} >/dev/null 2>&1; done
          fi
        elif [ "$MODE" = work ] && [ $((NOW - LAST)) -ge "${IDLE_AFTER:-60}" ]; then
          echo "${IDLE_MIN:-0}" > $CC; MODE=idle; clocks_restore; echo "$(date) profile idle" >> $LOG
        fi
        sleep 1
      done
      echo "$CORECTL_MIN" > $CC; clocks_restore
    ) &
  fi
  N=0; W=0
  while true; do
    [ -f $G/disable-tune ] && { echo geeg > /sys/power/wake_unlock; echo "$(date) disabled" >> $LOG; exit 0; }
    # llama-server: higher priority, top-app scheduling group, fast cores only
    for P in $(pgrep -f "$G/bin/llama-server"); do
      # re-pin if the kernel shrank the mask (core parking, hotplug)
      if [ -n "$BIGMASK" ] && ! taskset -p $P 2>/dev/null | grep -q "mask: $BIGMASK\$"; then
        for t in /proc/$P/task/*; do taskset -p $BIGMASK ${t##*/} >/dev/null 2>&1; done
        echo "$(date) re-pinned pid $P to $BIGMASK" >> $LOG
      fi
      [ "$(cat $T/.tuned 2>/dev/null)" = "$P" ] && continue
      for D in /dev/cpuset/top-app /dev/stune/top-app /dev/cpuctl/top-app; do
        [ -d $D ] && for t in /proc/$P/task/*; do echo ${t##*/} > $D/tasks 2>/dev/null; done
      done
      for t in /proc/$P/task/*; do
        renice -n $NICE -p ${t##*/} >/dev/null 2>&1
        [ -n "$BIGMASK" ] && taskset -p $BIGMASK ${t##*/} >/dev/null 2>&1
      done
      echo $P > $T/.tuned
      echo "$(date) tuned llama-server pid $P (nice $NICE, top-app, mask $BIGMASK)" >> $LOG
    done
    # OnePlus: no native limit, so switch charging off at CHG_HIGH and back on at CHG_LOW
    if [ "$CHARGE" = oneplus ]; then
      # The gauge can stick at 100% while the battery drains (seen on P1: "100%" at 3.3 V), so the voltage
      # decides too: charging goes off only at CHG_HIGH% and 4.0 V or more, and back on at CHG_LOW% or under 3.75 V.
      B=/sys/class/power_supply/battery; L=$(cat $B/capacity); E=$B/charging_enabled
      V=$(cat $B/voltage_now); V=$((V/1000))
      if [ "$L" -ge "$CHG_HIGH" ] && [ "$V" -ge 4000 ] && [ "$(cat $E)" = 1 ]; then echo 0 > $E; echo "$(date) battery $L% $V mV: charging off" >> $LOG; fi
      if { [ "$L" -le "$CHG_LOW" ] || [ "$V" -lt 3750 ]; } && [ "$(cat $E)" = 0 ]; then
        echo 1 > $E; [ -f $B/input_suspend ] && echo 0 > $B/input_suspend; echo "$(date) battery $L% $V mV: charging on" >> $LOG; fi
    fi
    # Wi-Fi watchdog: some phones (OnePlus seen) drop Wi-Fi and do not come back on their own;
    # after 3 checks (90 s) with no address, switch Wi-Fi off and on again
    if [ "$(settings get global wifi_on)" = 1 ] && ! ip -4 addr show wlan0 2>/dev/null | grep -q inet; then
      W=$((W+1)); if [ "$W" -ge 3 ]; then svc wifi disable; sleep 3; svc wifi enable; W=0; echo "$(date) no Wi-Fi address for 90 s: Wi-Fi restarted" >> $LOG; fi
    else W=0; fi
    # temperatures every 5 min: hottest zone (m°C or d°C as the kernel gives it) and battery (d°C)
    N=$((N+1))
    if [ $((N % 10)) = 1 ]; then
      MX=0; for z in /sys/class/thermal/thermal_zone*/temp; do v=$(cat $z 2>/dev/null); [ -n "$v" ] && [ "$v" -gt "$MX" ] 2>/dev/null && MX=$v; done
      echo "$(date +%FT%T) cpu_max=$MX battery=$(cat /sys/class/power_supply/battery/temp) level=$(cat /sys/class/power_supply/battery/capacity)" >> $T/temps.log
      [ "$(wc -c < $T/temps.log)" -gt 200000 ] && tail -c 100000 $T/temps.log > $T/t.1 && mv $T/t.1 $T/temps.log
    fi
    [ "$(wc -c < $LOG)" -gt 100000 ] && tail -c 50000 $LOG > $LOG.1 && mv $LOG.1 $LOG
    sleep 30
  done
) </dev/null >/dev/null 2>&1 &

exit 0
