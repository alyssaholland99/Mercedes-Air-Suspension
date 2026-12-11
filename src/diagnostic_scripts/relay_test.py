from gpiozero import OutputDevice
import sys

# Most relay boards are active-low (triggered by 0V / LOW).
# If your relays turn ON when they should be OFF, change active_high to True.
ACTIVE_HIGH = False

RELAYS = {
    "1": ("Compressor (GPIO 22)", OutputDevice(22, active_high=ACTIVE_HIGH, initial_value=True)),
    "2": ("Main Relief Valve (GPIO 23)", OutputDevice(23, active_high=ACTIVE_HIGH, initial_value=True)),
    "3": ("LHS Valve (GPIO 24)", OutputDevice(24, active_high=ACTIVE_HIGH, initial_value=True)),
    "4": ("RHS Valve (GPIO 25)", OutputDevice(25, active_high=ACTIVE_HIGH, initial_value=True)),
}

def print_status():
    print("\n--- Relay Status ---")
    for key, (name, device) in RELAYS.items():
        state = "OFF" if device.value else "ON"
        print(f"  [{key}] {name}: {state}")
    print("--------------------")

print("Relay Diagnostic Tool")
print("Enter 1-4 to toggle a relay, 'a' to turn all OFF, or 'q' to quit.")

try:
    while True:
        print_status()
        choice = input("Select option: ").strip().lower()

        if choice in RELAYS:
            name, device = RELAYS[choice]
            device.toggle()
            print(f"Toggled {name} -> {'ON' if device.value else 'OFF'}")
        elif choice == "a":
            for _, device in RELAYS.values():
                device.off()
            print("All relays turned OFF.")
        elif choice == "q":
            break
        else:
            print("Invalid input. Use 1, 2, 3, 4, 'a', or 'q'.")

except KeyboardInterrupt:
    pass
finally:
    for _, device in RELAYS.values():
        device.off()
        device.close()
    print("\nCleaned up GPIO and exited.")
