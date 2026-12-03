#!/bin/bash -e
# SPDX-License-Identifier: BSD-3-Clause
#
# kuiper2.0 - Embedded Linux for Analog Devices Products
#
# Copyright (c) 2026 Analog Devices, Inc.
# Author: Alisa-Dariana Roman <alisa.roman@analog.com>

echo "RPi 5 Workstation Setup"

WORKDIR="/opt/datax-kuiper-workshop"
mkdir $WORKDIR

echo "Installing Kuiper Imager"
apt install -y /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/kuiper-imager_2.0.0_arm64.deb
rm /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/kuiper-imager_2.0.0_arm64.deb

echo "Preparing 32-bit Kuiper image to be customized for CoraZ7s"
wget -O $WORKDIR/image.zip https://packages.analog.com/public/raw/files/kuiper_basic_32_image_2026.1.0.zip

echo "Preparing BOOT.BIN"
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/BOOT.bin $WORKDIR

echo "Preparing the setup script"
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/setup-datax-kuiper-workshop.sh /usr/bin
chmod +x /usr/bin/setup-datax-kuiper-workshop.sh
/usr/bin/setup-datax-kuiper-workshop.sh

echo "Installing dependencies"
apt install -y --no-install-recommends picocom pipx

echo "Installing Claude Code"
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/install-claude-code.sh /usr/bin
chmod +x /usr/bin/install-claude-code.sh
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/install-claude-code.service /etc/systemd/system/
systemctl enable install-claude-code.service
echo 'export PATH="/home/analog/.local/bin:$PATH"' >> /etc/bash.bashrc

echo "Preparing Python Game"
apt install -y --no-install-recommends python3-pygame python3-numpy
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/tilt_maze /home/analog/

echo "Installing Linux for Analog Attach"
git clone --depth 1 -b xlnx/release/v6.12.y-2026r1 https://github.com/analogdevicesinc/linux.git /home/analog/linux
chown -R analog:analog /home/analog/linux

echo "Installing Analog Attach CLI"
apt install -y --no-install-recommends npm python3-dev
wget -O /tmp/analog-attach-cli.tgz https://github.com/analogdevicesinc/analog-attach/releases/download/v0.2.0-ga/analog-attach-cli-0.2.0-ga.tgz
npm install -g /tmp/analog-attach-cli.tgz
rm -f /tmp/analog-attach-cli.tgz

echo "Preparing booklet"
mv /stages/07.extra-tweaks/01.extra-scripts/examples-rpi5-kuiper/kuiper.html /home/analog/
chown -R analog:analog /home/analog/kuiper.html
