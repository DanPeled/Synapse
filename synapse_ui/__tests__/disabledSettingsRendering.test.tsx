import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BackendContextProvider } from "@/services/backend/backendContext";
import { PipelineConfigControl } from "@/app/dashboard/pipeline_config_control";
import {
  MessageProto,
  MessageTypeProto,
} from "@/generated/messages/v1/message";
import {
  PipelineProto,
  PipelineTypeProto,
  SetDisabledSettingsMessageProto,
} from "@/generated/messages/v1/pipeline";
import { SettingMetaProto } from "@/generated/settings/v1/settings";
import { SettingValueProto } from "@/generated/settings/v1/value";

let onOpen: () => void = () => {};
let onMessage: (data: ArrayBufferLike) => void = () => {};

jest.mock("@/services/websocket", () => ({
  WebSocketWrapper: jest.fn().mockImplementation((_url, options) => {
    onOpen = options.onOpen;
    onMessage = options.onMessage;
    return { connect: jest.fn(), sendBinary: jest.fn(), close: jest.fn() };
  }),
}));

const settings = [
  {
    name: "mode",
    category: "Bounded Settings",
    constraint: {
      type: 8, // ENUMERATED
      constraint: {
        enumerated: {
          options: [
            { key: "Static", value: SettingValueProto.create({ intValue: 0 }) },
            { key: "Sweep", value: SettingValueProto.create({ intValue: 1 }) },
          ],
        },
      },
    },
  },
  {
    name: "sweep_speed",
    category: "Bounded Settings",
    constraint: {
      type: 1, // NUMBER
      constraint: { numeric: { min: 10, max: 200, step: 5 } },
    },
  },
] as unknown as SettingMetaProto[];

const pipelineType = {
  type: "BoundedSettingsExamplePipeline",
  settings,
} as unknown as PipelineTypeProto;

const pipeline = {
  index: 0,
  cameraid: 0,
  name: "p",
  type: "BoundedSettingsExamplePipeline",
  settingsValues: {},
  disabledSettings: ["sweep_speed"],
} as unknown as PipelineProto;

function sendMessage(msg: MessageProto) {
  act(() => {
    onMessage(MessageProto.encode(msg).finish().buffer);
  });
}

function TestApp() {
  return (
    <BackendContextProvider>
      <ConfigConsumer />
    </BackendContextProvider>
  );
}

let latest: {
  pipelines?: Map<number, Map<number, PipelineProto>>;
  types?: Map<string, PipelineTypeProto>;
  connected?: boolean;
} = {};

function ConfigConsumer() {
  const { useBackendContext } = require("@/services/backend/backendContext");
  const state = useBackendContext();
  latest = {
    pipelines: state.pipelines,
    types: state.pipelinetypes,
    connected: state.connection.backend,
  };
  return (
    <PipelineConfigControl
      selectedPipeline={state.pipelines.get(0)?.get(0)}
      selectedPipelineType={state.pipelinetypes.get(
        state.pipelines.get(0)?.get(0)?.type ?? "",
      )}
      backendConnected={state.connection.backend}
      setSetting={jest.fn()}
      setPipelines={jest.fn()}
      pipelines={state.pipelines.get(0) ?? new Map()}
      locked={false}
    />
  );
}

describe("disabled settings rendering end-to-end", () => {
  it("hides settings from ADD_PIPELINE and updates on SET_DISABLED_SETTINGS", async () => {
    render(<TestApp />);
    act(() => onOpen());

    sendMessage(
      MessageProto.create({
        type: MessageTypeProto.MESSAGE_TYPE_PROTO_SEND_PIPELINE_TYPES,
        pipelineTypeInfo: [pipelineType],
      }),
    );
    sendMessage(
      MessageProto.create({
        type: MessageTypeProto.MESSAGE_TYPE_PROTO_ADD_PIPELINE,
        pipelineInfo: pipeline,
      }),
    );

    expect(latest.pipelines?.get(0)?.get(0)?.disabledSettings).toEqual([
      "sweep_speed",
    ]);

    await userEvent.click(screen.getByText("Bounded Settings"));
    expect(screen.getByText("Mode")).toBeTruthy();
    expect(screen.queryByText("Sweep Speed")).toBeNull();

    sendMessage(
      MessageProto.create({
        type: MessageTypeProto.MESSAGE_TYPE_PROTO_SET_DISABLED_SETTINGS,
        setDisabledSettings: SetDisabledSettingsMessageProto.create({
          pipelineIndex: 0,
          cameraid: 0,
          disabledSettings: [],
        }),
      }),
    );

    expect(screen.getByText("Sweep Speed")).toBeTruthy();
  });

  it("replaces controls when a pipeline changes type via ADD_PIPELINE", async () => {
    const oldType = {
      type: "ApriltagPipeline",
      settings: [
        {
          name: "old_flag",
          category: "Old Settings",
          constraint: { type: 5, constraint: { boolean: {} } }, // BOOLEAN
        },
      ],
    } as unknown as PipelineTypeProto;

    render(<TestApp />);
    act(() => onOpen());

    sendMessage(
      MessageProto.create({
        type: MessageTypeProto.MESSAGE_TYPE_PROTO_SEND_PIPELINE_TYPES,
        pipelineTypeInfo: [oldType, pipelineType],
      }),
    );
    sendMessage(
      MessageProto.create({
        type: MessageTypeProto.MESSAGE_TYPE_PROTO_ADD_PIPELINE,
        pipelineInfo: {
          index: 0,
          cameraid: 0,
          name: "p",
          type: "ApriltagPipeline",
          settingsValues: {},
          disabledSettings: [],
        } as unknown as PipelineProto,
      }),
    );

    await userEvent.click(screen.getByText("Old Settings"));
    expect(screen.getByText("Old Flag")).toBeTruthy();
    expect(screen.queryByText("Mode")).toBeNull();

    sendMessage(
      MessageProto.create({
        type: MessageTypeProto.MESSAGE_TYPE_PROTO_ADD_PIPELINE,
        pipelineInfo: pipeline,
      }),
    );

    expect(latest.pipelines?.get(0)?.get(0)?.type).toBe(
      "BoundedSettingsExamplePipeline",
    );
    await userEvent.click(screen.getByText("Bounded Settings"));
    expect(screen.queryByText("Old Flag")).toBeNull();
    expect(screen.getByText("Mode")).toBeTruthy();
    expect(screen.queryByText("Sweep Speed")).toBeNull();
  });
});
