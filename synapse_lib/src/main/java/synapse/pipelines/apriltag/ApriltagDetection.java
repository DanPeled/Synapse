// SPDX-FileCopyrightText: 2025 Dan Peled
// SPDX-FileCopyrightText: 2026 Dan Peled
//
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Generated from schema/synapse_lib.json. Do not edit by hand.
// Run `python tools/generate_synapse_lib.py` to regenerate.

package synapse.pipelines.apriltag;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.util.Arrays;
import org.wpilib.math.geometry.Rotation3d;
import org.wpilib.math.geometry.Transform3d;
import org.wpilib.math.geometry.Translation3d;

/** Represents a single detected AprilTag, including its screen-space position. */
public class ApriltagDetection {

  /** The unique ID of the detected AprilTag. */
  @JsonProperty("tag_id")
  public int tagID;

  /** The Hamming distance of the detection. Lower values are more accurate. */
  public int hamming;

  /** The center of the tag in screen space, as [x, y] pixels. */
  public double[] tagPose_screenSpace;

  /**
   * The camera-to-tag transform as [x, y, z, roll, pitch, yaw] in degrees, or null when
   * unavailable.
   */
  public double[] cameraPose_tagSpace;

  /** The alternate camera-to-tag transform for an ambiguous tag, or null when unavailable. */
  @JsonProperty("alternate_cameraPose_tagSpace")
  public double[] alternateCameraPose_tagSpace;

  /**
   * Single-tag pose ambiguity: 0.0 when both solutions fit equally well, 1.0 when unambiguous. 0.0
   * when unavailable.
   */
  public double ambiguity;

  /** The reprojection error of the accepted single-tag pose estimate. 0.0 when unavailable. */
  @JsonProperty("tag_error")
  public double tagError;

  /** Default constructor. */
  public ApriltagDetection() {}

  /**
   * Returns the tag's horizontal position in screen space.
   *
   * @return the tag's horizontal screen-space position
   */
  public double tx() {
    return tagPose_screenSpace[0];
  }

  /**
   * Returns the tag's vertical position in screen space.
   *
   * @return the tag's vertical screen-space position
   */
  public double ty() {
    return tagPose_screenSpace[1];
  }

  /**
   * Returns the accepted camera-to-tag transform as a WPILib Transform3d.
   *
   * @return the camera-to-tag transform, or {@code null} when unavailable
   */
  public Transform3d cameraPose_tagSpace3d() {
    return toCameraToTargetTransform3d(cameraPose_tagSpace);
  }

  /**
   * Returns the alternate camera-to-tag transform for ambiguous single-tag estimates.
   *
   * @return the alternate camera-to-tag transform, or {@code null} when unavailable
   */
  public Transform3d alternateCameraPose_tagSpace3d() {
    return toCameraToTargetTransform3d(alternateCameraPose_tagSpace);
  }

  private static Transform3d toCameraToTargetTransform3d(double[] estimate) {
    if (estimate == null || estimate.length < 6) {
      return null;
    }
    return new Transform3d(
        new Translation3d(estimate[0], estimate[1], estimate[2]),
        new Rotation3d(
            Math.toRadians(estimate[3]),
            Math.toRadians(estimate[4]),
            Math.toRadians(estimate[5])));
  }

  @Override
  public boolean equals(Object o) {
    if (this == o) return true;
    if (!(o instanceof ApriltagDetection)) return false;
    ApriltagDetection that = (ApriltagDetection) o;
    return tagID == that.tagID
        && hamming == that.hamming
        && Arrays.equals(tagPose_screenSpace, that.tagPose_screenSpace)
        && Arrays.equals(cameraPose_tagSpace, that.cameraPose_tagSpace)
        && Arrays.equals(alternateCameraPose_tagSpace, that.alternateCameraPose_tagSpace)
        && Double.compare(ambiguity, that.ambiguity) == 0
        && Double.compare(tagError, that.tagError) == 0;
  }

  @Override
  public int hashCode() {
    int result = tagID;
    result = 31 * result + hamming;
    result = 31 * result + Arrays.hashCode(tagPose_screenSpace);
    result = 31 * result + Arrays.hashCode(cameraPose_tagSpace);
    result = 31 * result + Arrays.hashCode(alternateCameraPose_tagSpace);
    result = 31 * result + Double.hashCode(ambiguity);
    result = 31 * result + Double.hashCode(tagError);
    return result;
  }
}
