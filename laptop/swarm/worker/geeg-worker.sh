#!/system/bin/sh
# Geeg worker: starts llama-server on the phone's Wi-Fi address (port 8092) and keeps it running.
# Installed as /data/adb/service.d/geeg-worker.sh (Magisk runs it at late boot).
# Never blocks boot: all work happens in a detached background loop.
# Kill switch:  su -c touch /data/geeg/disable   (stops it within 15 s and keeps it off after reboots)
# Settings:     /data/geeg/serve.conf  (MODEL=..., THREADS=4, CPUMASK=f0, CTX=4096, LOADMODE=mmap+mlock, HOST=0.0.0.0)
#               HOST unset: bind the Wi-Fi address only. HOST=0.0.0.0: also reachable over USB through
#               `adb forward` (the phones stay on USB; ~2x faster than Wi-Fi in the RPC test).
# Remove:       su -c rm /data/adb/service.d/geeg-worker.sh ; su -c pkill -f /data/geeg/bin/llama-server

G=/data/geeg
[ -f $G/disable ] && exit 0

(
  LOG=$G/worker.log
  echo "$(date) geeg-worker starting" > $LOG
  while true; do
    if [ -f $G/disable ]; then
      pkill -f $G/bin/llama-server
      echo "$(date) disabled" >> $LOG
      exit 0
    fi
    IP=$(ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \([0-9.]*\)\/.*/\1/p' | head -1)
    HOST=""; [ -f $G/serve.conf ] && HOST=$(sed -n 's/^HOST="*\([0-9.]*\)"*$/\1/p' $G/serve.conf)
    [ -n "$HOST" ] && IP=$HOST   # fixed bind address: no restart when Wi-Fi changes, starts without Wi-Fi
    PID=$(pgrep -f "$G/bin/llama-server" | head -1)
    if [ -n "$PID" ] && [ -n "$IP" ] && [ "$IP" != "$RUN_IP" ]; then
      echo "$(date) Wi-Fi address changed to $IP, restarting" >> $LOG
      kill $PID; sleep 3; PID=""
    fi
    if [ -z "$PID" ] && [ -n "$IP" ]; then
      MODEL=""; THREADS=4; CPUMASK=""; CTX=4096; LOADMODE=""; HOST=""
      [ -f $G/serve.conf ] && . $G/serve.conf
      TOKEN=$(sed -n 's/.*"token": *"\([^"]*\)".*/\1/p' $G/worker.json)
      if [ -n "$MODEL" ] && [ -f "$G/models/$MODEL" ] && [ -n "$TOKEN" ]; then
        RUN_IP=$IP
        echo "$TOKEN" > $G/api-key; chmod 600 $G/api-key   # a file, so the token is not in `ps`
        TS=""; [ -n "$CPUMASK" ] && TS="taskset $CPUMASK"; LM=""; [ -n "$LOADMODE" ] && LM="-lm $LOADMODE"
        echo "$(date) starting $MODEL on $IP:8092 threads=$THREADS mask=$CPUMASK" >> $LOG
        $TS $G/bin/llama-server -m "$G/models/$MODEL" --host "$IP" --port 8092 \
          --api-key-file $G/api-key -t "$THREADS" -c "$CTX" --parallel 1 --no-webui $LM \
          >> $G/server.log 2>&1 &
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
