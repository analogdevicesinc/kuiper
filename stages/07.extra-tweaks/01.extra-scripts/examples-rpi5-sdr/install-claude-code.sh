#!/bin/bash
# SPDX-License-Identifier: BSD-3-Clause
#
# kuiper2.0 - Embedded Linux for Analog Devices Products
#
# Copyright (c) 2026 Analog Devices, Inc.
# Author: Alisa-Dariana Roman <alisa.roman@analog.com>

set -u

export HOME=/home/analog
CLAUDE_BIN="$HOME/.local/bin/claude"
INSTALL_URL="https://claude.ai/install.sh"

if [ -x "$CLAUDE_BIN" ]; then
	exit 0
fi

attempts=0
max_attempts=120
until curl -fsS --max-time 10 -o /dev/null "$INSTALL_URL"; do
	attempts=$((attempts + 1))
	if [ "$attempts" -ge "$max_attempts" ]; then
		echo "install-claude-code: no network after ~30 min; will retry on next boot." >&2
		exit 0
	fi
	echo "install-claude-code: waiting for network (attempt ${attempts}/${max_attempts})..."
	sleep 15
done

echo "install-claude-code: network is up, installing Claude Code..."
curl -fsSL "$INSTALL_URL" | bash

sleep 1

$CLAUDE_BIN mcp add --scope user pyadi-iio -- /home/analog/.venv-mcp/bin/python3 /usr/local/bin/pyadi-iio-mcp
