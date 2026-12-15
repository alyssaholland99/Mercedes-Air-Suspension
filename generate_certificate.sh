openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout /suspension/src/key.pem \
  -out /suspension/src/cert.pem \
  -days 3650 \
  -subj "/CN=air-suspension.local" \
  -addext "subjectAltName=DNS:air-suspension.local,IP:192.168.0.117,IP:10.42.0.1" \
  -addext "basicConstraints=critical,CA:TRUE"