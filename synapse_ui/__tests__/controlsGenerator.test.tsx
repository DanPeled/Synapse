import { SettingMetaProto } from "@/generated/settings/v1/settings";
import { PipelineProto } from "@/generated/messages/v1/pipeline";
import {
  generateControlFromSettingMeta,
  isSettingDisabled,
} from "@/services/controls_generator";

describe("disabled settings controls", () => {
  const setting = {
    name: "controlled_setting",
    category: "Results",
    constraint: { type: 1, boolConstraint: {} },
    default: { boolValue: false },
  } as unknown as SettingMetaProto;

  it("omits conditionally disabled settings rather than rendering them", () => {
    const pipeline = PipelineProto.create({
      disabledSettings: ["controlled_setting"],
    });

    expect(isSettingDisabled("controlled_setting", pipeline)).toBe(true);
    expect(
      generateControlFromSettingMeta({
        setting,
        selectedPipeline: pipeline,
        setSetting: jest.fn(),
        setPipelines: jest.fn(),
        pipelines: new Map(),
        locked: false,
      }),
    ).toBeUndefined();
  });

  it("renders settings that are not disabled", () => {
    const pipeline = PipelineProto.create({ disabledSettings: ["other"] });

    expect(isSettingDisabled("controlled_setting", pipeline)).toBe(false);
    expect(
      generateControlFromSettingMeta({
        setting,
        selectedPipeline: pipeline,
        setSetting: jest.fn(),
        setPipelines: jest.fn(),
        pipelines: new Map(),
        locked: false,
      }),
    ).toBeDefined();
  });
});
