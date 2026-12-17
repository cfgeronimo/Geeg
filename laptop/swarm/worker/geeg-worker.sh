#!/system/bin/sh
# Geeg worker: starts llama-server on the phone's Wi-Fi address (port 8092) and keeps it running.
# Installed as /data/adb/service.d/geeg-worker.sh (Magisk runs it at late boot).
# Never blocks boot: all work happens in a detached background loop.
# Kill switch:  su -c touch /data/geeg/disable   (stops it within 15 s and keeps it off after reboots)
# Settings:     /data/geeg/serve.conf  (MODEL=..., THREADS=4, CPUMASK=f0, CTX=4096, LOADMODE=mmap, HOST=0.0.0.0)
# mlock is ignored unless ALLOW_MLOCK=1: a locked model starved Android and froze P8 and the N30.
# Heat guard: CPU >= HEAT_CPU_C (serve.conf, default 85, 70-109 allowed) or battery >= 45 C pauses the model server (SIGSTOP, so the running job waits) and
# writes $G/cooling; 15 C under the CPU limit and below 40 C battery it resumes. Works without the laptop.
# Memory guard: MemAvailable under MINFREE_KB (300 MB) for 30 s stops the model server and waits 5 min.
#               HOST unset: bind the Wi-Fi address only. HOST=0.0.0.0: also reachable over USB through
#               `adb forward` (the phones stay on USB; ~2x faster than Wi-Fi in the RPC test).
# Pause:        /data/geeg/pause-until holds an end time (epoch seconds, this phone's clock): until then the model
#               server stays stopped (an eval run has the phone's RAM); after it the file goes and serving comes
#               back by itself, so a run that dies leaves no phone switched off. The run renews it every few minutes.
# Router mode:  ROUTER=1 in serve.conf (off by default). One llama-server router serves every GGUF in $G/models;
#               MODEL is loaded at start (router.ini, load-on-startup) and the others load on request by name
#               (swap.py, or a request's "model" field), at most MODELS_MAX at once (default 1; least recently used
#               goes first). The guards act on every llama-server process (router and its model instance).
#               Undo: remove the ROUTER line and pkill -f $G/bin/llama-server.
# Speed (plan /mnt/project-files/geeg/research/SWARM_SPEED_RESEARCH.md; all off unless set in serve.conf):
#               SPEC=ngram-mod      speculative decoding from text already in the prompt (no extra model)
#               DRAFT=<file>.gguf   a small model from $G/models that guesses ahead for MODEL (same vocabulary only:
#                                   never for the coder); adds draft-simple to SPEC; SPEC_N = tokens guessed (default 3)
#               PARALLEL=2          two jobs at once; CTX stays the per-job context (the server gets CTX x PARALLEL,
#                                   /props reports CTX per slot)
#               In router mode SPEC goes to every model ([*] in router.ini) and DRAFT only to MODEL's section.
#               Undo: remove the lines and pkill -f $G/bin/llama-server.
# Remove:       su -c rm /data/adb/service.d/geeg-worker.sh ; su -c pkill -f /data/geeg/bin/llama-server

G=${G:-/data/geeg}

# speed-begin (tested by test_speed.py)
# speed_setup: from serve.conf's PARALLEL, CTX, SPEC, SPEC_N, DRAFT sets CTXALL, SPECALL and SP (single-model flags)
speed_setup() {
  case "$PARALLEL" in [1-4]) ;; *) PARALLEL=1 ;; esac
  CTXALL=$((CTX * PARALLEL))
  # a missing draft file is skipped (logged), never a failed start
  if [ -n "$DRAFT" ] && [ ! -f "$G/models/$DRAFT" ]; then
    echo "$(date) draft $DRAFT missing, running without it" >> ${LOG:-/dev/null}; DRAFT=""
  fi
  case "$SPEC_N" in [1-9]|1[0-6]) ;; *) SPEC_N=3 ;; esac
  SPECALL=$SPEC; [ -n "$DRAFT" ] && SPECALL="draft-simple${SPEC:+,$SPEC}"
  SP=""; [ -n "$SPECALL" ] && SP="--spec-type $SPECALL --spec-draft-n-max $SPEC_N"
  [ -n "$DRAFT" ] && SP="$SP -md $G/models/$DRAFT"
  return 0
}
# router_ini: the router preset; SPEC for every model ([*]), the draft only for MODEL (the coder has another vocabulary)
router_ini() {
  echo 'version = 1'
  [ -n "$SPEC" ] && printf '[*]\nspec-type = %s\nspec-draft-n-max = %s\n' "$SPEC" "$SPEC_N"
  printf '[%s]\nload-on-startup = true\n' "${MODEL%.gguf}"
  [ -n "$DRAFT" ] && printf 'spec-type = %s\nspec-draft-n-max = %s\nmodel-draft = %s\n' "$SPECALL" "$SPEC_N" "$G/models/$DRAFT"
  return 0
}
# speed-end

[ -n "$GEEG_TEST" ] && return 0 2>/dev/null
[ -f $G/disable ] && exit 0

(
  LOG=$G/worker.log
  echo "$(date) geeg-worker starting" > $LOG
  LOW=0; HOLD=0
  while true; do
    if [ -f $G/pause-until ]; then
      U=$(cat $G/pause-until 2>/dev/null); NOW=$(date +%s)
      if [ -n "$U" ] && [ "$U" -gt "$NOW" ] 2>/dev/null; then
        pkill -f $G/bin/llama-server && echo "$(date) paused until $U (eval run)" >> $LOG
        sleep 15; continue
      fi
      rm -f $G/pause-until; echo "$(date) pause over, serving again" >> $LOG
    fi
    if [ -f $G/disable ]; then
      pkill -f $G/bin/llama-server
      echo "$(date) disabled" >> $LOG
      exit 0
    fi
    IP=$(ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \([0-9.]*\)\/.*/\1/p' | head -1)
    HOST=""; [ -f $G/serve.conf ] && HOST=$(sed -n 's/^HOST="*\([0-9.]*\)"*$/\1/p' $G/serve.conf)
    [ -n "$HOST" ] && IP=$HOST   # fixed bind address: no restart when Wi-Fi changes, starts without Wi-Fi
    PID=$(pgrep -f "$G/bin/llama-server" | head -1)
    # heat guard (CPU in m°C; zones may report d°C or °C)
    # hottest real sensor; lmh-dcvs and *limit* zones hold a limit, not a temperature
    C=0; for z in /sys/class/thermal/thermal_zone*; do case "$(cat $z/type 2>/dev/null)" in *lmh*|*limit*|*ibat*|*vbat*|*soc*|battery) continue ;; esac
      v=$(cat $z/temp 2>/dev/null); [ -n "$v" ] && [ "$v" -gt "$C" ] 2>/dev/null && C=$v; done
    [ "$C" -le 150 ] && C=$((C*1000)); [ "$C" -le 1500 ] && C=$((C*100))
    B=$(cat /sys/class/power_supply/battery/temp 2>/dev/null); B=${B:-0}
    # CPU limit per phone (speed plan step B): HEAT_CPU_C in serve.conf, default 85; resume 15 C under it.
    # The battery limit stays 45 C on every phone. coordinator.py reads the same line, so both act alike.
    HC=$(sed -n 's/^HEAT_CPU_C="*\([0-9]*\)"*$/\1/p' $G/serve.conf 2>/dev/null | tail -1)
    case "$HC" in [7-9][0-9]|10[0-9]) ;; *) HC=85 ;; esac
    if [ ! -f $G/cooling ] && { [ "$C" -ge $((HC * 1000)) ] || [ "$B" -ge 450 ]; }; then
      touch $G/cooling; chmod 644 $G/cooling; [ -n "$PID" ] && pkill -STOP -f $G/bin/llama-server
      echo "$(date) heat guard: cpu ${C} m°C battery ${B} d°C, model server paused" >> $LOG
    elif [ -f $G/cooling ] && [ "$C" -lt $(((HC - 15) * 1000)) ] && [ "$B" -lt 400 ]; then
      rm -f $G/cooling; [ -n "$PID" ] && pkill -CONT -f $G/bin/llama-server
      echo "$(date) heat guard: cpu ${C} m°C battery ${B} d°C, resumed" >> $LOG
    fi
    if [ -f $G/cooling ]; then sleep 15; continue; fi
    MINFREE_KB=300000; [ -f $G/serve.conf ] && M=$(sed -n 's/^MINFREE_KB=\([0-9]*\)$/\1/p' $G/serve.conf) && [ -n "$M" ] && MINFREE_KB=$M
    AVAIL=$(sed -n 's/^MemAvailable: *\([0-9]*\).*/\1/p' /proc/meminfo)
    if [ -n "$PID" ] && [ -n "$AVAIL" ] && [ "$AVAIL" -lt "$MINFREE_KB" ]; then
      LOW=$((LOW+1))
      if [ "$LOW" -ge 2 ]; then
        echo "$(date) memory guard: MemAvailable ${AVAIL} kB < ${MINFREE_KB} kB for 30 s, stopping model server for 5 min" >> $LOG
        pkill -f $G/bin/llama-server; sleep 3; PID=""; LOW=0; HOLD=20
      fi
    else LOW=0; fi
    if [ "$HOLD" -gt 0 ]; then HOLD=$((HOLD-1)); sleep 15; continue; fi
    if [ -n "$PID" ] && [ -n "$IP" ] && [ "$IP" != "$RUN_IP" ]; then
      echo "$(date) Wi-Fi address changed to $IP, restarting" >> $LOG
      pkill -f $G/bin/llama-server; sleep 3; PID=""
    fi
    if [ -z "$PID" ] && [ -n "$IP" ]; then
      MODEL=""; THREADS=4; CPUMASK=""; CTX=4096; LOADMODE=""; HOST=""; ALLOW_MLOCK=""; MINFREE_KB=300000
      ROUTER=""; MODELS_MAX=1; SPEC=""; DRAFT=""; SPEC_N=3; PARALLEL=1
      # llama-server keeps up to 8 GB of old prompts in RAM by default (--cache-ram 8192); the agent barely reuses
      # prompts, so keep at most 128 MB, none on phones with 4 GB or less (serve.conf may set CACHERAM)
      MT=$(sed -n 's/^MemTotal: *\([0-9]*\).*/\1/p' /proc/meminfo); CACHERAM=128; [ "${MT:-0}" -le 4500000 ] && CACHERAM=0
      [ -f $G/serve.conf ] && . $G/serve.conf
      case "$LOADMODE" in *mlock*) [ "$ALLOW_MLOCK" = 1 ] || LOADMODE=mmap ;; esac
      TOKEN=$(sed -n 's/.*"token": *"\([^"]*\)".*/\1/p' $G/worker.json)
      if [ -n "$MODEL" ] && [ -f "$G/models/$MODEL" ] && [ -n "$TOKEN" ]; then
        RUN_IP=$IP
        echo "$TOKEN" > $G/api-key; chmod 600 $G/api-key   # a file, so the token is not in `ps`
        TS=""; [ -n "$CPUMASK" ] && TS="taskset $CPUMASK"; LM=""; [ -n "$LOADMODE" ] && LM="-lm $LOADMODE"
        speed_setup
        if [ "$ROUTER" = 1 ]; then
          # the start model loads at once; every other GGUF in $G/models is listed and loads by name
          # speed settings go in the preset, not the command line (command-line values would override every model's)
          router_ini > $G/router.ini
          echo "$(date) starting router ($MODEL loaded, max $MODELS_MAX) on $IP:8092 threads=$THREADS mask=$CPUMASK parallel=$PARALLEL spec=${SPECALL:-off}" >> $LOG
          $TS $G/bin/llama-server --models-dir $G/models --models-preset $G/router.ini --models-max "$MODELS_MAX" \
            --host "$IP" --port 8092 --api-key-file $G/api-key -t "$THREADS" -c "$CTXALL" --parallel "$PARALLEL" --no-webui \
            --cache-ram "$CACHERAM" $LM >> $G/server.log 2>&1 &
        else
        echo "$(date) starting $MODEL on $IP:8092 threads=$THREADS mask=$CPUMASK cache-ram=${CACHERAM}MB parallel=$PARALLEL spec=${SPECALL:-off}" >> $LOG
        $TS $G/bin/llama-server -m "$G/models/$MODEL" --host "$IP" --port 8092 \
          --api-key-file $G/api-key -t "$THREADS" -c "$CTXALL" --parallel "$PARALLEL" --no-webui --cache-ram "$CACHERAM" $LM $SP \
          >> $G/server.log 2>&1 &
        fi
      else
        echo "$(date) not starting: model, worker.json or token missing" >> $LOG
      fi
    fi
    # keep the logs small
    [ "$(wc -c < $G/server.log 2>/dev/null || echo 0)" -gt 1000000 ] && tail -c 200000 $G/server.log > $G/server.log.1 && mv $G/server.log.1 $G/server.log
    sleep 15
  done
) </dev/null >/dev/null 2>&1 &

exit 0
