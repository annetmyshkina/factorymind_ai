#!/bin/sh
set -eu

: "${MQTT_SUBSCRIBER_PASSWORD:?MQTT_SUBSCRIBER_PASSWORD is required}"
: "${MQTT_PUBLISHER_PASSWORD:?MQTT_PUBLISHER_PASSWORD is required}"
: "${MQTT_TELEMETRY_TOPIC:?MQTT_TELEMETRY_TOPIC is required}"

case "$MQTT_TELEMETRY_TOPIC" in
    *[!A-Za-z0-9_+/#.-]*|*#*)
        echo "MQTT_TELEMETRY_TOPIC contains unsupported characters" >&2
        exit 1
        ;;
esac
if [ "$(printf %s "$MQTT_TELEMETRY_TOPIC" | tr -cd + | wc -c)" -ne 1 ]; then
    echo "MQTT_TELEMETRY_TOPIC must contain exactly one '+' level" >&2
    exit 1
fi

password_file=/mosquitto/data/passwords
mosquitto_passwd -b -c "$password_file" factorymind-api "$MQTT_SUBSCRIBER_PASSWORD"
mosquitto_passwd -b "$password_file" factorymind-simulator "$MQTT_PUBLISHER_PASSWORD"

cat > /mosquitto/data/acl <<EOF
user factorymind-api
topic read $MQTT_TELEMETRY_TOPIC

user factorymind-simulator
topic write $MQTT_TELEMETRY_TOPIC
topic write healthcheck
EOF

chown 1883:1883 "$password_file" /mosquitto/data/acl
chmod 600 "$password_file" /mosquitto/data/acl
chown -R 1883:1883 /mosquitto/log

exec /docker-entrypoint.sh /usr/sbin/mosquitto -c /mosquitto/config/mosquitto.conf
