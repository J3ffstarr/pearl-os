if [ -n "$PS1" ]; then
  case "$(tty)" in
    /dev/tty1) /usr/local/sbin/pearl-info ;;
    *) cat /etc/profile.d/vaporwave-motd.txt ;;
  esac
fi
