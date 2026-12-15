./install_deps.sh
./generate_certificate.sh
./setup_service.sh
./create_wifi.sh
sudo sed -i 's/127\.0\.1\.1.*/127.0.1.1\tair-suspension/' /etc/hosts
hostnamectl set-hostname air-suspension
sudo systemctl enable --now avahi-daemon