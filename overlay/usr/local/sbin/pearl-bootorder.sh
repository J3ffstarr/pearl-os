#!/bin/bash
# pearl-bootorder: keep VaporwaveOS first. Delegates to pearl-bootfix, which puts the
# VaporwaveOS NVMe entry first and the Hive USB after it, and never prefers Windows.
# On legacy BIOS the bootfix service handles GRUB defaults instead.
if [ -x /usr/local/sbin/pearl-bootfix.sh ]; then
  exec /usr/local/sbin/pearl-bootfix.sh
fi
exit 0
