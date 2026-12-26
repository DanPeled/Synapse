import {
  MessageProto,
  MessageTypeProto,
} from "@/generated/messages/v1/message";
import {
  PipelineProto,
  SetDisabledSettingsMessageProto,
} from "@/generated/messages/v1/pipeline";

describe("disabled settings proto codecs", () => {
  it("round-trips disabled settings on PipelineProto", () => {
    const message = PipelineProto.create({
      index: 2,
      cameraid: 3,
      disabledSettings: ["first", "second"],
    });

    const decoded = PipelineProto.decode(
      PipelineProto.encode(message).finish(),
    );
    expect(decoded.disabledSettings).toEqual(["first", "second"]);
    expect(PipelineProto.fromJSON(PipelineProto.toJSON(message))).toEqual(
      message,
    );

    // Payload produced by the Python generated codec.
    const fromPython = PipelineProto.decode(
      Buffer.from("0a01701001280232046761696e32086578706f73757265", "hex"),
    );
    expect(fromPython.disabledSettings).toEqual(["gain", "exposure"]);
  });

  it("round-trips SET_DISABLED_SETTINGS messages", () => {
    const disabled = SetDisabledSettingsMessageProto.create({
      pipelineIndex: 2,
      cameraid: 3,
      disabledSettings: ["mySetting"],
    });
    const message = MessageProto.create({
      type: MessageTypeProto.MESSAGE_TYPE_PROTO_SET_DISABLED_SETTINGS,
      setDisabledSettings: disabled,
    });

    const decoded = MessageProto.decode(MessageProto.encode(message).finish());
    expect(decoded.type).toBe(
      MessageTypeProto.MESSAGE_TYPE_PROTO_SET_DISABLED_SETTINGS,
    );
    expect(decoded.setDisabledSettings).toEqual(disabled);

    // Payload produced by the Python createMessage() for SET_DISABLED_SETTINGS.
    const fromPython = MessageProto.decode(
      Buffer.from("081cc2010a080110021a046761696e", "hex"),
    );
    expect(fromPython.type).toBe(
      MessageTypeProto.MESSAGE_TYPE_PROTO_SET_DISABLED_SETTINGS,
    );
    expect(fromPython.setDisabledSettings).toEqual(
      SetDisabledSettingsMessageProto.create({
        pipelineIndex: 1,
        cameraid: 2,
        disabledSettings: ["gain"],
      }),
    );
  });
});
