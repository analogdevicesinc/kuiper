#!/bin/bash -e
# SPDX-License-Identifier: BSD-3-Clause
#
# kuiper2.0 - Embedded Linux for Analog Devices Products
#
# Copyright (c) 2026 Analog Devices, Inc.

echo "RPi 5 ADALM-LSMSPG Workshop Setup"

WORKSHOP_USER=analog
WORKSHOP_URL="https://swdownloads.analog.com/cse/workshops/datax-workshops-tools-for-ls_dec_2.zip"
export DEBIAN_FRONTEND=noninteractive

mkdir -p /home/${WORKSHOP_USER}

apt-get update
apt-get install -y wget unzip gpg sudo

# Visual Studio Code repository (the workshop package Recommends 'code')
curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /tmp/microsoft.gpg
install -D -o root -g root -m 644 /tmp/microsoft.gpg /etc/apt/keyrings/packages.microsoft.gpg
rm /tmp/microsoft.gpg
echo "deb [arch=amd64,arm64 signed-by=/etc/apt/keyrings/packages.microsoft.gpg] https://packages.microsoft.com/repos/code stable main" \
	> /etc/apt/sources.list.d/vscode.list
apt-get update

# Download and install the tools-for-ls workshop package
WORK_DIR=$(mktemp -d)
wget -O "${WORK_DIR}/tools-for-ls.zip" "${WORKSHOP_URL}"
unzip -o "${WORK_DIR}/tools-for-ls.zip" -d "${WORK_DIR}"
# Use apt (not dpkg -i) so dependencies are resolved; skip the -dbgsym package
apt-get install -y "${WORK_DIR}"/datax-workshops-tools-for-ls_*_arm64.deb
rm -rf "${WORK_DIR}"

# Boot the default Raspberry Pi 5 kernel instead of the generic 4kB-page
# kernel8.img: with kernel8.img the I2C devices (AD5593R, LM75) are not detected.
sed -i 's/^kernel=kernel8.img/#kernel=kernel8.img/' /boot/config.txt

# The setup script calls sudo, which cannot allocate a pty inside the build
# chroot and cannot resolve the build container hostname. Work around both only
# while the script runs.
echo 'Defaults !use_pty' > /etc/sudoers.d/99-build-no-pty
chmod 440 /etc/sudoers.d/99-build-no-pty
BUILD_HOST=$(hostname)
HOSTS_BACKUP=$(mktemp)
cp /etc/hosts "${HOSTS_BACKUP}"
echo "127.0.0.1 ${BUILD_HOST}" >> /etc/hosts

# Provision the workspace for the default user (groups, boot overlay, exercises,
# Desktop launchers, Zephyr workspace + SDK)
SUDO_USER=${WORKSHOP_USER} datax-workshops-tools-for-ls-setup

rm -f /etc/sudoers.d/99-build-no-pty
cat "${HOSTS_BACKUP}" > /etc/hosts
rm -f "${HOSTS_BACKUP}"
