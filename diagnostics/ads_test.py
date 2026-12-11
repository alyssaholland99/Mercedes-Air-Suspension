import time
import board
import busio
import adafruit_ads1x15.ads1115 as ADS
from adafruit_ads1x15.ads1x15 import Pin
from adafruit_ads1x15.analog_in import AnalogIn

i2c = busio.I2C(board.SCL, board.SDA)
ads = ADS.ADS1115(i2c)

# Optional: Set the gain (default is 1, which is +/- 4.096V)
# ads.gain = 1

# Create a single-ended input on channel 0 (A0)
chan0 = AnalogIn(ads, Pin.A0)
chan1 = AnalogIn(ads, Pin.A1)
chan2 = AnalogIn(ads, Pin.A2)
chan3 = AnalogIn(ads, Pin.A3)



while True:
    print(f"Raw A0: {chan0.value}")
    print(f"Raw A1: {chan1.value}")
    print(f"Raw A2: {chan2.value}")
    print(f"Raw A3: {chan3.value}")
    time.sleep(0.5)
