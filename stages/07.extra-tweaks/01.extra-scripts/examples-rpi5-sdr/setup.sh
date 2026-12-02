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

# Install Visual Studio Code
wget -O vscode.deb "https://code.visualstudio.com/sha/download?build=stable&os=linux-deb-arm64"
echo "n" | dpkg -i vscode.deb
rm vscode.deb

echo 'alias code="code --use-inmemory-secretstorage"' >> /etc/bash.bashrc

# Install Claude for analog user
su - analog -c "mkdir -p /home/analog/.claude/downloads && curl -fsSL https://claude.ai/install.sh | bash"
echo 'export PATH="/home/analog/.local/bin:$PATH"' >> /etc/bash.bashrc
