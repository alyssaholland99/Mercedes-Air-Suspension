openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout /suspension/src/key.pem \
  -out /suspension/src/cert.pem \
  -days 3650 \
  -subj "/CN=Air Suspension Control" \
  -addext "subjectAltName=IP:192.168.0.117" \
  -addext "basicConstraints=critical,CA:TRUE"