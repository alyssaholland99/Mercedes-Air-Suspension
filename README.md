# Mercedes Air Suspension

This project was designed for an W639 Mercedes-Benz with Airmatic suspension but it may work with other Mercedes vehicles with the same setup. 

This is for completely replacing the suspension controller in order to give you more control and improving the maintainability of vehicles with this suspension. 

## Photos


### Main Control
This is the main control screen, it allow you to change height for each side individually or together. It also has routines so you don't have to hold the button in order to set the correct height.

![Main Screen](https://github.com/alyssaholland99/Mercedes-Air-Suspension/blob/main/images/Air%20Suspension%20Control%20-%20Main.png?raw=true)


### Calibration Screen
All height sensors give a different value from factory, they therefore need to be calibrated with this screen

![Calibration Screen](https://github.com/alyssaholland99/Mercedes-Air-Suspension/blob/main/images/Air%20Suspension%20Control%20-%20Calibration.png?raw=true)

### Finished Hardware

![Setting Up](https://github.com/alyssaholland99/Mercedes-Air-Suspension/blob/main/images/Lid%20Off.jpg?raw=true)

![Finished](https://github.com/alyssaholland99/Mercedes-Air-Suspension/blob/main/images/Finished.jpg?raw=true)

## Required Components

This is made for a Raspberry Pi - Any Linux SBC should be able to run it with some modifictions.
I used a RPi4 (2GB)

- Raspberry Pi (or any SBC)
- SD Card (32GB+)
- 12V to USB C (3A) adapter
- 12V 40A 4 Pin SPST 12AWG Harness Socket
- 12V 40A 4 Pin Relay (same as socket)
- 1x PCB (files in repo)
- 4x 4 Pin Songle 10A relays
- SMD Multilayer Ceramic Capacitor, 10 µF, 25 V, 0805 [2012 Metric], ± 10%, X5R
- SMD Multilayer Ceramic Capacitor, 0.1 µF, 25 V, 0805 [2012 Metric], ± 10%, X8L
- SMD Multilayer Ceramic Capacitor, 22 µF, 25 V, 0805 [2012 Metric], ± 20%, X5R
- ADS1115IDGST
- Wire-To-Board Terminal Block, 3.5 mm, 6 Ways, 28 AWG, 16 AWG, 1 mm², Screw
- Wire-To-Board Terminal Block, 2.54 mm, 4 Ways, 26 AWG, 20 AWG, 0.5 mm², Screw
- Multiple (x2+) 2x20 40 Pin Stacking Female Headers
- ULN2803A Darlington Driver IC (18p SMD)
- M2.5 standoff kit (for securing the Pi)

Most of these components are available on the Farnell/Digikey website and any that aren't available are available on eBay/Amazon without issue. 

## Software Setup instructions

1. Install Raspberry Pi OS Lite (aka no Deskop environment to reduce power consumption) either in the 32 bit or 64 bit (preferred) version. Enable SSH as you work though the process and a Ethernet cable would be useful. If you set your username and password, you shouldn't even need to plug a display into it. 

2. SSH into the RPi by finding the address on your network and entering your username and password. 

3. Run `sudo raspi-config`, navigate to interface options, enable i2c and save. 

4. Run `sudo apt-get update && sudo apt-get upgrade -y` to ensure that the latest packages are installed on your device. 

5. Run `sudo apt-get install git -y`

6. Run `cd / && git clone https://github.com/alyssaholland99/Mercedes-Air-Suspension.git /suspension && cd /suspension`

7. If you want to change the WiFi name and password, you can run `nano create_wifi.sh` and change it in there (CTRL + X to exit and save)

8. Run `./create_wifi.sh` to set up your hotspot

9. Run `./install_deps.sh` to install the required packages

10. Run it with `cd src && python3 app.py`

11. Once you've checked it works by just typing in your Pi's IP address into your browser, you can set it up so it runs automatically - Use CTRL + C to exit the program and then run `cd /suspension && ./setup_service.sh` 

12. The software should be set up now! Now to wire it into your vehicle

## Hardware Setup

How here comes the scary bit, cutting the wires from your old controller and putting them in the board you've built.




