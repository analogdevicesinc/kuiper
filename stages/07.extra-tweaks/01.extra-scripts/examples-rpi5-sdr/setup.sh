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
apt install -y fastmcp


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

#Install mcp server pyadi-iio
python3 -m pip install "pyadi-iio[mcp]" --break-system-packages
python3 -m pip install "genalyzer[fftw]" --break-system-packages
python3 -m pip install matplotlib --break-system-packages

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
mkdir -p /home/analog/Desktop/

echo "Created Claude Code skill dirs"

mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/waterfall/SKILL.md /home/analog/.claude/skills/capture-data-pluto/
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/FPVideoDetSkill /home/analog/.claude/skills/
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/sdr_exercises.zip /home/analog/Desktop/
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-sdr/what-sw-for-my-sdr.html /home/analog/Desktop/
cd /home/analog/Desktop/
unzip /home/analog/Desktop/sdr_exercises.zip
chown -R analog:analog /home/analog/Desktop/exercises/
rm -rf /home/analog/Desktop/sdr_exercises.zip
cd

chown -R analog:analog /home/analog/.claude/

echo 'export PATH="/home/analog/.local/bin:$PATH"' >> /etc/bash.bashrc
