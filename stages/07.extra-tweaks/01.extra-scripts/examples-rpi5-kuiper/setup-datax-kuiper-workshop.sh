#!/bin/bash

WORKSHOPDIR="/home/analog/datax-kuiper-workshop"

rm -rf $WORKSHOPDIR

echo "Removed old /home/analog/datax-kuiper-workshop"

cp -rf /opt/datax-kuiper-workshop /home/analog

echo "Copied fresh /home/analog/datax-kuiper-workshop"

unzip $WORKSHOPDIR/image.zip -d $WORKSHOPDIR
rm $WORKSHOPDIR/image.zip
mv $WORKSHOPDIR/image_2026-09-21-ADI-Kuiper-Linux-armhf.img $WORKSHOPDIR/image_kuiper_32_basic_2026.1.0.img

echo "Prepared arm32 image to be customized for Cora"
