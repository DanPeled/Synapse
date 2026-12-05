---
description: Connect the coprocessor to your robot network and reach its dashboard and camera streams.
icon: network-wired
---

# Networking

The coprocessor needs to be on the same network as your robot controller, your driver station, and your development computer. This page covers the physical connections and the addresses Synapse uses.

## Physical connection

{% hint style="tip" %}
When using a Synapse coprocessor off robot, the simplest option is a direct USB connection: on supported boards the device appears as a USB Ethernet adapter, so you can reach the dashboard, SSH, and file transfer without a router. If your board does not support USB gadget mode, plug it into a physical router or radio, then connect your laptop to the same network.
{% endhint %}

{% tabs fullWidth="true" %}
{% tab title="New Radio (2025-present)" %}
{% hint style="warning" %}
Make sure the radio's DIP switches 1 and 2 are **off**. Otherwise the radio's PoE feature may electrically damage your coprocessor. [More info.](https://frc-radio.vivid-hosting.net/overview/wiring-your-radio#power-over-ethernet-poe-for-downstream-devices)
{% endhint %}

<figure><img src="../../.gitbook/assets/networking-diagram-vividhosting.webp" alt=""><figcaption></figcaption></figure>
{% endtab %}

{% tab title="Old Radio (pre 2025)" %}
We **strongly** recommend using a network switch on your robot. The second radio port on older FRC radios is known to be unreliable and can cause connection drops during competition.

<figure><img src="../../.gitbook/assets/networking-diagram.webp" alt=""><figcaption></figcaption></figure>
{% endtab %}
{% endtabs %}

## Addresses and ports

Replace `<device-ip>` with the coprocessor's IP address.

| Service | Address | Notes |
| --- | --- | --- |
| Web dashboard | `http://<device-ip>:3000` | Open this in a browser |
| UI WebSocket | `ws://<device-ip>:8765` | Used by the dashboard automatically |
| Camera streams | `http://<device-ip>:118X/?action=stream` | First camera is `1180`, then `1181`, `1182`, … |
| SSH / deploy | `ssh <user>@<device-ip>` | Port `22` |
| Device discovery | UDP `45454` | Used by Synapse Manager and `device add` automatic discovery |

{% hint style="warning" %}
Camera streams use **HTTP**, not HTTPS. If the stream does not load, check that you are using `http://` and the correct port.
{% endhint %}

The runtime also publishes its dashboard address to NetworkTables under the `web_ui` key, so robot code or a dashboard can discover it.

## Direct USB connection

Images include a USB gadget service that runs on boards with a USB **device-mode** controller. Plug a USB data cable from your computer into the board's device-mode port and the coprocessor presents a composite USB device:

- **USB Ethernet** for SSH, deploy, the dashboard, and camera streams. The board uses an IPv4 **link-local** address (`169.254.x.x`), which Windows, macOS, and Linux assign automatically. You do not need to configure a static IP on your laptop.
- **USB mass storage** with a small FAT volume containing connection details and a drop folder for file transfer.

Supported boards include:

| Board family | Examples |
| --- | --- |
| Raspberry Pi | Pi 4, Pi Zero 2 W |
| RK3588 | Orange Pi 5, Radxa Rock 5B |

{% hint style="info" %}
Boards without a USB device-mode controller, such as most x86_64 mini PCs, skip the gadget service and continue to work over ordinary Ethernet.
{% endhint %}

The device derives a stable link-local address from its board serial, so the address stays the same across reboots. Discovery also works over the USB link: `python -m synapse_installer device add` and Synapse Manager broadcast on every host interface, and the device answers on the interface the ping arrived on. That means you can add and deploy to a USB-connected device without any router networking.

{% hint style="warning" %}
Use the port labeled as USB device/OTG, not a host USB port. A charge-only cable will power the board but will not create the network or storage interface.
{% endhint %}

## Finding the device IP

On the device:

```bash
hostname -I
```

Or from your development computer, try the hostname you configured:

```bash
ping <hostname>.local
```

On a USB connection, look for the new network interface and use its `169.254.x.x` address. See [Direct USB connection](#direct-usb-connection).

Synapse Manager and `python -m synapse_installer device add` also discover devices automatically over UDP port `45454`. Discovery broadcasts on every host interface, so it finds devices over Ethernet, Wi-Fi, or a direct USB link. See [Synapse Manager](../../usage/project-management/synapse-manager.md) and [Project Management](../../usage/project-management/README.md#add-or-remove-devices).

## Configuring the device network

You can set the team number, NetworkTables table name, hostname, static address, and network interface from the dashboard:

1. Open `http://<device-ip>:3000`.
2. Go to **Settings**.
3. Use the **Network Settings** card.

See [Settings Page](../../usage/built-in-pipelines-1/settings-page.md#network-settings) for each field.

{% hint style="info" %}
If you enable **Static Address**, the runtime adds a secondary address on the selected physical interface while DHCP stays enabled. Use an address on the same subnet as your robot network; the suggested team address is a good starting point.
{% endhint %}

## Team number and NetworkTables

The **Team Number** setting decides which NetworkTables server the runtime connects to when it is not running in `--server` or `--sim` mode.

- On a robot, this is the robot controller's team number.
- If the team number is wrong, robot code will not see any Synapse data.
- Changing the team number requires a runtime restart.

The **NetworkTable** setting is the root table name Synapse publishes under. It defaults to `Synapse`. Robot code must use the same name when constructing a `SynapseCamera`.

## Working without a robot

Use one of these modes:

```bash
python main.py --server    # start a local NetworkTables server
python main.py --sim       # connect to a local simulation server
```

See [Working without a robot](../../usage/working-without-a-robot.md).
