#!/bin/bash -e
# SPDX-License-Identifier: BSD-3-Clause
#
# kuiper2.0 - Embedded Linux for Analog Devices Products
#
# Copyright (c) 2026 Analog Devices, Inc.

echo "RPi 5 SDR Workshop Setup"

mkdir -p /home/analog

# Install Debian package for general exercises
apt install -y picocom
apt install -y python3-virtualenv

#Install Genalyzer library
cd /home/analog/
git clone --depth 1 https://github.com/analogdevicesinc/genalyzer.git
cd genalyzer
mkdir build
cd build
cmake ..
make
make install
ldconfig

#Go back to root home
cd

# Install pyadi-iio system-wide for the exercises
# No [mcp] extra: it would pull fastmcp and a conflicting rpds-py
python3 -m pip install pyadi-iio --break-system-packages
python3 -m pip install "genalyzer[fftw]" --break-system-packages
python3 -m pip install matplotlib --break-system-packages

# Create venv for MCP servers. Avoids version conflict for rpds-py between pip (needed by fastmcp) and apt-get (needed by gnuradio)
python3 -m virtualenv --system-site-packages /home/analog/.venv-mcp
# Install the pyadi-iio MCP server (and fastmcp) in the venv only
/home/analog/.venv-mcp/bin/pip install "pyadi-iio[mcp]"

# Install Visual Studio Code
wget -O vscode.deb "https://code.visualstudio.com/sha/download?build=stable&os=linux-deb-arm64"
echo "n" | dpkg -i vscode.deb
rm vscode.deb

echo 'alias code="code --use-inmemory-secretstorage"' >> /etc/bash.bashrc

mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/install-claude-code.sh /usr/bin
chmod +x /usr/bin/install-claude-code.sh
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/install-claude-code.service /etc/systemd/system/
systemctl enable install-claude-code.service

mkdir -p /home/analog/.claude/skills/
mkdir -p /home/analog/.claude/skills/capture-data-pluto/

echo "Created Claude Code skill dirs"

mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/waterfall/SKILL.md /home/analog/.claude/skills/capture-data-pluto/
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/FPVideoDetSkill /home/analog/.claude/skills/
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/sdr_exercises.zip /home/analog/
cd /home/analog/
unzip /home/analog/sdr_exercises.zip
chown -R analog:analog /home/analog/exercises/
rm -rf /home/analog/sdr_exercises.zip
cd

# Many of the previous steps leave files that are owned by root.
# Change everything in /home/analog to be owned by analog
chown -R analog:analog /home/analog

echo 'export PATH="/home/analog/.local/bin:$PATH"' >> /etc/bash.bashrc
