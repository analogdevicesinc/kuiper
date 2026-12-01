#!/bin/bash

rm -rf /home/analog/datax-kuiper-workshop

echo "Removed old /home/analog/datax-kuiper-workshop"

cp -rf /opt/datax-kuiper-workshop /home/analog

echo "Copied fresh /home/analog/datax-kuiper-workshop"
