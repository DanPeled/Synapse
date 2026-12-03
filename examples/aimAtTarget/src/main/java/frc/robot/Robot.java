package frc.robot;

import org.wpilib.drive.DifferentialDrive;
import org.wpilib.drivers.motor.PWMSparkMax;
import org.wpilib.driverstation.Joystick;
import org.wpilib.framework.TimedRobot;
import org.wpilib.hardware.rotation.Encoder;
import org.wpilib.math.geometry.Pose2d;
import org.wpilib.simulation.DifferentialDrivetrainSim;
import org.wpilib.simulation.EncoderSim;
import org.wpilib.smartdashboard.Field2d;
import org.wpilib.system.RobotController;
import org.wpilib.telemetry.Telemetry;
import synapse.SynapseCamera;
import synapse.SynapsePipelineType;
import synapse.pipelines.apriltag.ApriltagResult;

public class Robot extends TimedRobot {
  // ID of the AprilTag we want to target
  public static final int TAG_ID = 1;

  // Motor controllers for left and right sides
  private final PWMSparkMax leftMotor = new PWMSparkMax(Constants.LEFT_MOTOR_PORT);
  private final PWMSparkMax rightMotor = new PWMSparkMax(Constants.RIGHT_MOTOR_PORT);

  // Differential drive object for arcade or tank drive
  private final DifferentialDrive drive = new DifferentialDrive(leftMotor, rightMotor);

  // Joystick for manual control
  private final Joystick stick = new Joystick(Constants.JOYSTICK_PORT);

  // Wheel encoders for distance and velocity feedback
  private final Encoder leftEncoder =
      new Encoder(Constants.LEFT_ENCODER_A, Constants.LEFT_ENCODER_B);
  private final Encoder rightEncoder =
      new Encoder(Constants.RIGHT_ENCODER_A, Constants.RIGHT_ENCODER_B);

  // Simulation objects (for testing without a real robot)
  private final DifferentialDrivetrainSim driveSim =
      DifferentialDrivetrainSim.createKitbotSim(
          DifferentialDrivetrainSim.KitbotMotor.DUAL_CIM_PER_SIDE,
          DifferentialDrivetrainSim.KitbotGearing.RATIO_10P71,
          DifferentialDrivetrainSim.KitbotWheelSize.SIX_INCH,
          null);

  private final EncoderSim leftEncoderSim = new EncoderSim(leftEncoder);
  private final EncoderSim rightEncoderSim = new EncoderSim(rightEncoder);

  // Field2d object for visualizing robot on the dashboard
  private final Field2d field = new Field2d();

  // Synapse camera for vision processing
  private final SynapseCamera camera =
      new SynapseCamera(SynapseConstants.CAMERA_NAME, SynapseConstants.PROCESSOR_NAME);

  /** Called once at the beginning of the robot program. */
  public Robot() {
    // Invert right side motors (depends on wiring/gearbox)
    rightMotor.setInverted(true);

    // Publish Field2d to telemetry for visualization
    Telemetry.log("Field", field);

    // Configure encoder distance per pulse (wheel circumference / pulses per
    // revolution)
    leftEncoder.setDistancePerPulse(Constants.DISTANCE_PER_PULSE);
    rightEncoder.setDistancePerPulse(Constants.DISTANCE_PER_PULSE);
  }

  @Override
  public void teleopPeriodic() {
    // Get joystick inputs for driving
    double forward = -stick.getY(); // forward/backward
    double turn = stick.getX(); // left/right rotation

    // AIM-TO-TAG LOGIC
    if (camera.getPipelineType() == SynapsePipelineType.kApriltag.typestring) {
      // Drain every frame published since the last loop. Using the unread queue
      // means no results are missed when the camera runs faster than the robot.
      var frames = camera.getAllUnreadResults(SynapsePipelineType.kApriltag);

      // Aim using the newest frame that contains a decoded result.
      ApriltagResult latest = null;
      for (var frame : frames) {
        if (frame.data.isPresent()) {
          latest = frame.data.get();
        }
      }

      if (latest != null) { // Check if we have any detected tags
        for (var tag : latest.tags) {
          if (tag.tagID == TAG_ID) { // Only target our specific tag
            double screenX = tag.tagPose_screenSpace[0]; // X position, 0 = center of screen

            // Deadband: if tag is close enough to center, don't turn
            double deadband = 0.05;
            if (Math.abs(screenX) > deadband) {
              // Proportional control to turn toward tag
              double AIM_AT_TARGET_KP = 0.8; // tuning constant, adjust for smoothness
              turn = AIM_AT_TARGET_KP * screenX;
            } else {
              turn = 0; // inside deadband, no turning
            }

            break; // stop after first matching tag
          }
        }
      }
    }

    // Drive the robot with joystick + aiming adjustment
    drive.arcadeDrive(forward, turn);
  }

  @Override
  public void simulationPeriodic() {
    // Apply motor voltages to drivetrain simulation
    driveSim.setInputs(
        leftMotor.getThrottle() * RobotController.getBatteryVoltage(),
        rightMotor.getThrottle() * RobotController.getBatteryVoltage());

    driveSim.update(0.02); // Advance simulation by 20ms (match TimedRobot period)

    // Update simulated encoders with positions and velocities from drivetrain sim
    leftEncoderSim.setDistance(driveSim.getLeftPosition());
    leftEncoderSim.setRate(driveSim.getLeftVelocity());
    rightEncoderSim.setDistance(driveSim.getRightPosition());
    rightEncoderSim.setRate(driveSim.getRightVelocity());

    // Update robot pose on Field2d for visualization
    Pose2d pose = driveSim.getPose();
    field.setRobotPose(pose);
  }
}
