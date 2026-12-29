use serde::{Deserialize, Serialize};
use std::net::UdpSocket;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct DiscoveryResponse {
    pub ip: String,
    pub hostname: String,
    pub nickname: String,
    pub team_number: u32,
    pub version: String,
    pub username: String,
    #[serde(default)]
    pub addresses: Vec<String>,
    #[serde(default, rename = "directLink")]
    pub direct_link: bool,
}

const PORT: u16 = 45454;
const PING: &str = "PING_DISCOVERY";
// Broadcast address for IPv4 link-local subnets, used by direct Ethernet
// cables (the image tries 169.254.194.1 first on its built-in Ethernet).
const LINK_LOCAL_BROADCAST: &str = "169.254.255.255";
// Broadcast address of the Synapse image's USB-C gadget subnet
// (10.12.194.1/28 with a DHCP server on the link; see
// synapse_imager/payload/network/05-synapse-usb-gadget.network).
const GADGET_BROADCAST: &str = "10.12.194.15";

/// Pick the advertised address best suited for reaching `source` (the reply's
/// source address): an exact match first, then any address on the same /16.
/// Falls back to the responder's `ip` field.
fn pick_address(addresses: &[String], source: &str, fallback: &str) -> String {
    if let Some(exact) = addresses.iter().find(|a| a.as_str() == source) {
        return exact.clone();
    }
    let source_prefix = source.split('.').take(2).collect::<Vec<_>>().join(".");
    for address in addresses {
        let prefix = address.split('.').take(2).collect::<Vec<_>>().join(".");
        if !prefix.is_empty() && prefix == source_prefix {
            return address.clone();
        }
    }
    fallback.to_string()
}

#[derive(Serialize)]
pub struct ScanResult {
    pub devices: Vec<DiscoveryResponse>,
}

fn discover_devices_with_socket(socket: &UdpSocket) -> Vec<DiscoveryResponse> {
    socket.set_broadcast(true).ok();
    socket
        .set_read_timeout(Some(Duration::from_millis(100)))
        .ok();

    // The global broadcast (router/robot network), the link-local broadcast
    // (direct Ethernet cable), and the USB-C gadget subnet broadcast
    // (10.12.194.0/28) are all covered. Sending to an unused broadcast address
    // is harmless.
    let targets = [
        format!("255.255.255.255:{PORT}"),
        format!("{LINK_LOCAL_BROADCAST}:{PORT}"),
        format!("{GADGET_BROADCAST}:{PORT}"),
    ];

    for target in &targets {
        socket.send_to(PING.as_bytes(), target).ok();
    }

    let mut buf = [0u8; 2048];
    let mut results = Vec::new();

    let start = Instant::now();

    while start.elapsed() < Duration::from_millis(500) {
        match socket.recv_from(&mut buf) {
            Ok((size, src)) => {
                let msg = String::from_utf8_lossy(&buf[..size]);

                if let Ok(mut device) = serde_json::from_str::<DiscoveryResponse>(&msg) {
                    // Prefer an advertised address on the same subnet as the
                    // reply source (the device may have no default route).
                    let source = src.ip().to_string();
                    device.ip = pick_address(&device.addresses, &source, &device.ip);
                    results.push(device);
                }
            }
            Err(_) => {}
        }
    }

    results
}

fn discover_devices() -> Vec<DiscoveryResponse> {
    let socket = UdpSocket::bind("0.0.0.0:0").expect("failed to bind socket");

    discover_devices_with_socket(&socket)
}

#[tauri::command]
pub async fn scan_devices() -> ScanResult {
    tauri::async_runtime::spawn_blocking(|| ScanResult {
        devices: discover_devices(),
    })
    .await
    .unwrap()
}
