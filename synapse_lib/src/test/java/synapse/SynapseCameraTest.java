package synapse;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.msgpack.jackson.dataformat.MessagePackFactory;
import org.wpilib.math.geometry.Pose3d;
import org.wpilib.math.geometry.Rotation2d;
import org.wpilib.math.geometry.Translation3d;
import org.wpilib.networktables.NetworkTableType;
import synapse.pipelines.apriltag.ApriltagResult;
import synapse.pipelines.color.ColorResult;

class SynapseCameraTest {

  private SynapseCamera camera;
  private ObjectMapper mapper;

  @BeforeEach
  void setup() {
    camera = new SynapseCamera("TestCamera");
    mapper = new ObjectMapper(new MessagePackFactory());
  }

  @Test
  void testGetResultsIntArray() throws IOException {
    byte[] serialized = mapper.writeValueAsBytes(new int[] {1, 2, 3});

    Optional<int[]> results = camera.deserializeResults(new TypeReference<int[]>() {}, serialized);

    assertTrue(results.isPresent());
    assertArrayEquals(new int[] {1, 2, 3}, results.get());
  }

  @Test
  void testGetResultsApriltagResults() throws IOException {
    // Mirrors the runtime's MessagePack output: integer tag fields, list payloads,
    // and a nullable camera pose.
    Map<String, Object> payload =
        Map.of(
            "cameraEstimate_fieldSpace",
            new double[] {1.0, 2.0, 3.0, 4.0, 5.0, 6.0},
            "tags",
            List.of(
                Map.of(
                    "tag_id", 7,
                    "hamming", 1,
                    "tagPose_screenSpace", new int[] {320, 240})),
            "target",
            Map.of(
                "tag_id", 7,
                "hamming", 1,
                "tagPose_screenSpace", new int[] {320, 240}),
            "reprojection_error",
            1.25);

    Optional<ApriltagResult> results =
        camera.deserializeResults(
            new TypeReference<ApriltagResult>() {}, mapper.writeValueAsBytes(payload));

    assertTrue(results.isPresent());
    ApriltagResult result = results.get();
    assertEquals(1, result.tags.length);
    assertEquals(7, result.tags[0].tagID);
    assertEquals(1, result.tags[0].hamming);
    assertArrayEquals(new double[] {320, 240}, result.tags[0].tagPose_screenSpace);
    assertEquals(320, result.tags[0].tx());
    assertEquals(240, result.tags[0].ty());
    assertArrayEquals(
        new double[] {1.0, 2.0, 3.0, 4.0, 5.0, 6.0}, result.cameraEstimate_fieldSpace);
    assertNotNull(result.target);
    assertEquals(7, result.target.tagID);
    assertArrayEquals(new double[] {320, 240}, result.target.tagPose_screenSpace);
    assertEquals(1.25, result.reprojectionError);
    Pose3d pose = result.cameraEstimate_fieldSpace3d();
    assertNotNull(pose);
    assertEquals(1.0, pose.getX());
    assertEquals(3.0, pose.getZ());
    // The runtime sends roll/pitch/yaw in degrees; the accessor must convert to radians.
    assertEquals(Math.toRadians(4.0), pose.getRotation().getX(), 1e-9);
    assertEquals(Math.toRadians(5.0), pose.getRotation().getY(), 1e-9);
    assertEquals(Math.toRadians(6.0), pose.getRotation().getZ(), 1e-9);
  }

  @Test
  void testApriltagResultWithoutCameraEstimate() throws IOException {
    Map<String, Object> payload = new HashMap<>();
    payload.put("cameraEstimate_fieldSpace", null);
    payload.put("target", null);
    payload.put("tags", List.of());
    payload.put("reprojection_error", 0.0);

    Optional<ApriltagResult> results =
        camera.deserializeResults(
            new TypeReference<ApriltagResult>() {}, mapper.writeValueAsBytes(payload));

    assertTrue(results.isPresent());
    ApriltagResult result = results.get();
    assertNull(result.cameraEstimate_fieldSpace);
    assertNull(result.cameraEstimate_fieldSpace3d());
    assertNull(result.target);
    assertEquals(0, result.tags.length);
  }

  @Test
  void testIsUsingPipeline() {
    SynapseCamera camera =
        new SynapseCamera("PipeTest") {
          @Override
          public String getPipelineType() {
            return SynapsePipelineType.kApriltag.typestring;
          }
        };

    assertTrue(camera.isUsingPipeline(SynapsePipelineType.kApriltag));
    assertTrue(camera.isUsingPipeline(SynapsePipelineType.kApriltag.typestring));
    assertTrue(camera.isUsingPipeline("ApriltagPipeline"));
    assertFalse(camera.isUsingPipeline(SynapsePipelineType.kColor));
    assertFalse(camera.isUsingPipeline("ColorPipeline"));
  }

  @Test
  void testGetResultsColorResults() throws IOException {
    Map<String, Object> detection =
        Map.of("bbox", new int[] {1, 2, 3, 4}, "center", new double[] {2.5, 4.0}, "area", 12.0);
    Map<String, Object> payload =
        Map.of("timestamp", 1.5, "detections", List.of(detection), "main_detection", detection);

    Optional<ColorResult> results =
        camera.deserializeResults(
            new TypeReference<ColorResult>() {}, mapper.writeValueAsBytes(payload));

    assertTrue(results.isPresent());
    ColorResult result = results.get();
    assertEquals(1.5, result.timestamp);
    assertEquals(1, result.detections.length);
    assertArrayEquals(new double[] {1, 2, 3, 4}, result.detections[0].bbox);
    assertArrayEquals(new double[] {2.5, 4.0}, result.detections[0].center);
    assertEquals(12.0, result.detections[0].area);
    assertNotNull(result.main_detection);
  }

  @Test
  void testGetResultsFromFrameEnvelope() throws IOException {
    Map<String, Object> detection =
        Map.of("bbox", new int[] {1, 2, 3, 4}, "center", new double[] {2.5, 4.0}, "area", 12.0);
    Map<String, Object> data =
        Map.of("timestamp", 1.5, "detections", List.of(detection), "main_detection", detection);
    Map<String, Object> envelope = Map.of("sequence", 7, "timestamp", 12.5, "data", data);

    Optional<ColorResult> results =
        camera.deserializeResults(
            new TypeReference<ColorResult>() {}, mapper.writeValueAsBytes(envelope));

    assertTrue(results.isPresent());
    assertEquals(1.5, results.get().timestamp);
    assertEquals(1, results.get().detections.length);
  }

  @Test
  void testEmptyFrameEnvelopeDecodesToEmpty() throws IOException {
    Map<String, Object> envelope = new HashMap<>();
    envelope.put("sequence", 8);
    envelope.put("timestamp", 13.0);
    envelope.put("data", null);

    Optional<ColorResult> results =
        camera.deserializeResults(
            new TypeReference<ColorResult>() {}, mapper.writeValueAsBytes(envelope));

    assertTrue(results.isEmpty());
  }

  /** Custom result classes can use WPILib geometry directly; Synapse sends plain arrays. */
  static class CustomResult {
    public Pose3d pose;
    public Translation3d translation;
    public Rotation2d rotation;
  }

  @Test
  void testCustomResultWithGeometry() throws IOException {
    Map<String, Object> payload =
        Map.of(
            "pose", new double[] {1, 2, 3, 4, 5, 6},
            "translation", new double[] {7, 8, 9},
            "rotation", 90.0);

    Optional<CustomResult> results =
        camera.deserializeResults(
            new TypeReference<CustomResult>() {}, mapper.writeValueAsBytes(payload));

    assertTrue(results.isPresent());
    CustomResult result = results.get();
    assertEquals(1.0, result.pose.getX());
    assertEquals(3.0, result.pose.getZ());
    assertEquals(Math.toRadians(4.0), result.pose.getRotation().getX(), 1e-9);
    assertEquals(Math.toRadians(5.0), result.pose.getRotation().getY(), 1e-9);
    assertEquals(Math.toRadians(6.0), result.pose.getRotation().getZ(), 1e-9);
    assertEquals(7.0, result.translation.getX());
    assertEquals(9.0, result.translation.getZ());
    // Rotation2d is sent in degrees and must come back as the same angle.
    assertEquals(90.0, result.rotation.getDegrees(), 1e-9);
  }

  @Test
  void invalidResultsQueueCapacityIsRejected() {
    assertThrows(
        IllegalArgumentException.class, () -> new SynapseCamera("TestCamera", "Synapse", 0));
  }

  @Test
  void cacheKeysIncludeTheFullTablePath() {
    assertEquals(
        "/Synapse/Cam/settings/value", SynapseCamera.cacheKey("/Synapse/Cam/settings", "value"));
    assertEquals("/Synapse/Cam/data/value", SynapseCamera.cacheKey("/Synapse/Cam/data", "value"));
  }

  @Test
  void settingsUseOneLatestValueReaderPerTopic() {
    FakeSettingReader reader =
        new FakeSettingReader(new SynapseCamera.SettingValue(true, NetworkTableType.DOUBLE, 0.75));
    String key = SynapseCamera.Setting.kBrightness.getKey();
    camera.m_settingsTablePath = "/Synapse/Test/settings";
    camera.m_settingReaders.put(SynapseCamera.cacheKey(camera.m_settingsTablePath, key), reader);

    assertEquals(0.75, camera.getSetting(SynapseCamera.Setting.kBrightness).orElseThrow());
    assertEquals(0.75, camera.getSetting(SynapseCamera.Setting.kBrightness).orElseThrow());
    assertEquals(2, reader.reads);
    assertEquals(1, camera.m_settingReaders.size());
  }

  @Test
  void typeMismatchIsReportedOnlyOncePerSetting() {
    FakeSettingReader reader =
        new FakeSettingReader(
            new SynapseCamera.SettingValue(true, NetworkTableType.STRING, "wrong"));
    String key = SynapseCamera.Setting.kBrightness.getKey();
    List<String> warnings = new ArrayList<>();
    camera.m_settingsTablePath = "/Synapse/Test/settings";
    camera.m_warningReporter = warnings::add;
    camera.m_settingReaders.put(SynapseCamera.cacheKey(camera.m_settingsTablePath, key), reader);

    assertTrue(camera.getSetting(SynapseCamera.Setting.kBrightness).isEmpty());
    assertTrue(camera.getSetting(SynapseCamera.Setting.kBrightness).isEmpty());
    assertEquals(1, warnings.size());
    assertEquals(1, camera.m_warnedSettingKeys.size());
  }

  /** Deterministic setting reader that never touches NetworkTables. */
  private static final class FakeSettingReader implements SynapseCamera.SettingReader {
    private final SynapseCamera.SettingValue m_value;
    private int reads;

    private FakeSettingReader(SynapseCamera.SettingValue value) {
      m_value = value;
    }

    @Override
    public SynapseCamera.SettingValue read() {
      reads++;
      return m_value;
    }

    @Override
    public void close() {}
  }
}
