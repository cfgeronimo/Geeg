#!/data/data/com.termux/files/usr/bin/bash
# Installs the worker's coding / research toolset inside Termux (run as the Termux user via tx.sh).
# Log: ~/geeg/setup.log. Safe to run again.
set -u
mkdir -p ~/geeg ~/work ~/.ssh ~/.termux/boot
exec >>~/geeg/setup.log 2>&1
echo "== $(date) setup start"
export DEBIAN_FRONTEND=noninteractive
# maturin (Rust wheels such as primp, needed by ddgs) needs the Android API level
export ANDROID_API_LEVEL=$(/system/bin/getprop ro.build.version.sdk)
A="-y -o Dpkg::Options::=--force-confnew -o Dpkg::Options::=--force-confdef"
dpkg --configure -a
apt-get update && apt-get $A upgrade
apt-get $A install python git clang cmake nodejs openssh tmux ripgrep jq curl w3m \
  python-pip python-lxml python-pillow python-numpy rust binutils libxml2 libxslt
echo "== pip"
for p in trafilatura ddgs smolagents; do pip show -q "$p" 2>/dev/null && { echo "PIP_OK $p"; continue; }; pip install --no-cache-dir "$p" && echo "PIP_OK $p" || echo "PIP_FAIL $p"; done
if [ "${AIDER:-1}" = 1 ]; then timeout 1800 pip install --no-cache-dir aider-chat && echo "PIP_OK aider-chat" || echo "PIP_FAIL aider-chat"; fi
echo "== versions"
for c in python git clang cmake node ssh tmux rg jq curl w3m; do echo "$c: $($c --version 2>&1 | head -1)"; done
echo "== $(date) setup done"
