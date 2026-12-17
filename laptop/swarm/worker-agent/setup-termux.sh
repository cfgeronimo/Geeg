#!/data/data/com.termux/files/usr/bin/bash
# Installs the worker's coding / research toolset inside Termux (run as the Termux user via tx.sh).
# Log: ~/geeg/setup.log. Safe to run again.
set -u
mkdir -p ~/geeg ~/work ~/.ssh ~/.termux/boot
exec >>~/geeg/setup.log 2>&1
echo "== $(date) setup start"
export DEBIAN_FRONTEND=noninteractive
A="-y -o Dpkg::Options::=--force-confnew -o Dpkg::Options::=--force-confdef"
dpkg --configure -a
apt-get update && apt-get $A upgrade
apt-get $A install python git clang cmake nodejs openssh tmux ripgrep jq curl w3m \
  python-pip python-lxml python-pillow python-numpy rust binutils libxml2 libxslt
# No web or agent packages (ddgs, trafilatura, smolagents, aider-chat): the web goes only through the laptop's
# webgate, and job packages come from pushed wheels (design 3.3, step 12). Old installs are removed:
echo "== pip remove"
for p in ddgs trafilatura smolagents aider-chat; do pip show -q "$p" 2>/dev/null && pip uninstall -y "$p" && echo "PIP_REMOVED $p"; done
echo "== versions"
for c in python git clang cmake node ssh tmux rg jq curl w3m; do echo "$c: $($c --version 2>&1 | head -1)"; done
echo "== $(date) setup done"
