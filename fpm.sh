#!/bin/sh
# Start een eigen php-fpm (4 workers) op 127.0.0.1:PORT. Gebruik (als root, in /root/replay): sh fpm.sh PORT
CONF="/tmp/fpm_$1.conf"
cat > "$CONF" <<END
[global]
error_log = /tmp/fpm_$1.log
[www]
user = root
group = root
listen = 127.0.0.1:$1
pm = static
pm.max_children = 4
clear_env = no
END
exec /usr/sbin/php-fpm8.4 -F -R -y "$CONF"
