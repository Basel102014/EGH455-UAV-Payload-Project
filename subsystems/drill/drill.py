# import time
# import threading
# from gpiozero import AngularServo

# # GPIO 13 (Physical Pin 33)
# ELEVATION_SERVO_PIN = 13

# # Initialize the servo. 
# punch_servo = AngularServo(
#     ELEVATION_SERVO_PIN, 
#     initial_angle=0.0, 
#     min_angle=0.0, 
#     max_angle=180.0, 
#     min_pulse_width=0.0005, 
#     max_pulse_width=0.0025
# )

# # Simplified demo trajectory
# START_ANGLE = 0.0
# END_ANGLE = 51.0

# # Calculate steps and delays for a smooth 2-second ASCENT
# STEPS = 380
# STEP_DELAY = 2.0 / STEPS                        # ~0.0052 seconds per step
# ANGLE_STEP = (END_ANGLE - START_ANGLE) / STEPS  # ~0.134 degrees per step

# is_sampling = False 

# def initialize_mechanism():
#     """Call this once at the very start of your main payload script."""
#     print("Initializing drill: Locking servo to 0° (Fully Retracted)")
#     punch_servo.angle = START_ANGLE
#     # give it time to get there, then stop the pulses. gpiozero's software PWM
#     # wobbles on a busy Pi and the servo twitches while it's being driven
#     time.sleep(0.5)
#     punch_servo.detach()

# def simulate_soil_sampling():
#     global is_sampling
    
#     print("Initiating rapid descent (core punch)...")
#     # 1. Rapid Descent: Snap directly to 51 degrees
#     punch_servo.angle = END_ANGLE
        
#     print("Holding torque in sand...")
#     # 2. Hold final position (servo momentum + thrust finishes the cut)
#     time.sleep(3.0) 

#     print("Initiating 2-second smooth ascent...")
#     # 3. Smooth ascent (counting DOWN from 380 to 0)
#     for i in range(STEPS, -1, -1):
#         punch_servo.angle = START_ANGLE + (i * ANGLE_STEP)
#         time.sleep(STEP_DELAY)
        
#     print("Sampling complete. Mechanism locked at 0°.")
#     # stop the pulses again so it doesn't twitch while parked
#     time.sleep(0.3)
#     punch_servo.detach()

#     is_sampling = False

# def trigger_drilling_thread():
#     global is_sampling
#     if not is_sampling:
#         is_sampling = True
#         sampling_thread = threading.Thread(target=simulate_soil_sampling, daemon=True)
#         sampling_thread.start()

# # --- Bench Test Block ---
# if __name__ == "__main__":
#     # 1. Initialize right as the program starts
#     initialize_mechanism()
#     time.sleep(1) # Pause to let you verify it's locked
    
#     # 2. Run the test
#     print("Starting bench test...")
#     trigger_drilling_thread()
    
#     # 3. Keep the main program alive while the background thread runs
#     while is_sampling:
#         time.sleep(0.1)
        
#     print("Bench test complete. Exiting.")