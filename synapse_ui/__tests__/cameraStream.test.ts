import { resolveStreamUrl } from "@/widgets/cameraStream";

describe("resolveStreamUrl", () => {
  it("uses the page host for local camera hostnames", () => {
    expect(
      resolveStreamUrl(
        "http://camera.local.local:1181/?action=stream",
        "192.168.1.10",
      ),
    ).toBe("http://192.168.1.10:1181/?action=stream");
  });

  it("keeps camera hosts that are already routable", () => {
    expect(
      resolveStreamUrl("http://10.0.0.5:1181/?action=stream", "192.168.1.10"),
    ).toBe("http://10.0.0.5:1181/?action=stream");
  });

  it("leaves non-url stream values untouched", () => {
    expect(resolveStreamUrl("localhost", "192.168.1.10")).toBe("localhost");
  });
});
