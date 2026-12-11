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
- 5 way Wago connectors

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

How here comes the scary bit, cutting the wires from your old controller and putting them in the board you've built. You'll have to cut wires from your existing suspension for this. 

Before starting, strip a thick wire (1.5mm2+) and solder it to the underside of the connectors shown below - Black (Ground) needs to lay across 9, 10, 11 and 12 whereas Red (12V) needs to lay across 5, 6, 7 and 8. Make sure there's enough length on this cable to position the controller where you need. 

![Air Suspension Pinout](https://github.com/alyssaholland99/Mercedes-Air-Suspension/blob/main/images/Air%20Suspension%20Pinout.png?raw=true)

| Pin | Colour | Use | Notes |
|-----| ------ | --- | ----- |
| 1 | White | Compressor | Wire the white from the Relay to this |
| 2 | Black & Yellow | Main Pressure Relief Valve | |
| 3 | Green & Yellow | Left Hand Valve | |
| 4 | Red & Yellow | Right Hand Valve | |
| 5 | Red | 12V to USB C | For the Raspberry Pi | 
| 6 | Unused | | 12V power |
| 7 | Unused | | 12V power |
| 8 | Unused | | 12V power |
| 9 | Black | 12V to USB C | For the Raspberry Pi |
| 10 | Black | Relay Ground | Wire the black from the Relay to this |
| 11 | Unused | | Ground |
| 12 | Unused | | Ground |
| 13 | (Blue & Green) & (Blue & Yellow) | 3.3v reference to height sensor |  |
| 14 | (Brown & Green) & (Brown & Yellow) | Ground reference to height sensor |  |
| 15 | Yellow | Height Sensor | |
| 16 | Orange | Height Sensor | |
| 17 | Unused | | Can be used for the purple/green sensor cable for redundancy but not implemented in code |
| 18 | Unused | | Can be used for the purple/green sensor cable for redundancy but not implemented in code  |

In addition to this, you need to wire the Blue wire from the relay to the Blue & Grey wire from the Air Suspension controller.

You can then wire up the 12V and Ground using Wago connectors, the thick Red wire from the OEM controller is your 12V and the thick Brown is your Ground, cut those, strip and put each into their own Wago connector. 

Wire up the controller Red and Black you soldered earlier into the Wago, making sure to match the colours (Red to Red (12V) and Black to Brown (Ground)).

You'll then have to give the big relay 12V power, wire that into the Red (12V) Wago.

Once you've done all of those steps, it should be wired in correctly and as long as the Pi powers up using the 12V to USB C cable, you should be able to control your suspension using your phone. 

## Accessing via Hotspot

Connect to the WiFi network you set up earlier. 

The URL to access the controls via the hotspot is [http://10.42.0.1](http://10.42.0.1) which you should be able to access via your browser. 

## Testing

I've been testing this in the real world for a couple of months as of 11/12/2026 and had no issues so far, this repository will continue to be updated as I learn more and implement more features. 

## AI Disclosure

I'm a software engineer in my day job so I understand the code however I did use Gemini to help me with some sections of the code. 

All the reverse engineering of the Air Suspension controller and PCB were done manually.

## Warranty Disclaimer

All information, products, and services on this repository are provided on an "as is" and "as available" basis, without any warranties or representations of any kind, whether express or implied. I cannot be responsible if you break something. 

## Licencing

[GPL 3.0](https://www.gnu.org/licenses/gpl-3.0.txt)