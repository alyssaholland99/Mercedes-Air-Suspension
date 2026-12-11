cp ./systemd/air_suspension.service /etc/systemd/system/air_suspension.service
systemctl daemon-reload
systemctl enable air_suspension
systemctl start air_suspension