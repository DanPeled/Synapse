---
icon: cauldron
---

# Troubleshooting

This page covers the problems teams hit most often. Start with the section that matches the symptom.

## First steps

1. Open the dashboard at `http://<device-ip>:3000`.
2. Check the **Settings** page for device status, network settings, and free disk space.
3. Open **View Program Logs** (or press `~`) and look for errors.
4. If the runtime starts from a terminal, read the terminal output. Python tracebacks appear there.

The runtime combines repeated identical messages into one line with a count. That is normal. The count tells you how many times the same problem happened.

For a bug report, include the runtime version, device hardware, the log output, and the steps that reproduce the problem.

## The dashboard will not load

| Check | What to do |
| --- | --- |
| Device reachable | `ping <device-ip>` from your computer |
| Correct address | The runtime publishes its address under NetworkTables `web_ui` |
| Port | The dashboard uses port `3000`. Make sure your firewall allows it. |
| Runtime running | Check the device's terminal or service status |
| Same network | Your computer and the coprocessor must be on the same network |

If you are running on a laptop, try `http://localhost:3000`.

If the page loads but the camera stream is blank, refresh the browser. The stream is served over HTTP starting at port `1180`.

## USB direct connection does not appear

On boards that support USB gadget mode, the device should show up as a USB Ethernet adapter and a mass-storage drive. If it does not:

| Check | What to do |
| --- | --- |
| Port | Use the board's **device-mode / OTG** port, not a host USB port |
| Cable | Use a data cable, not a charge-only cable |
| Service | On the device, check `sudo systemctl status synapse-usb-gadget` |
| Board support | x86_64 mini PCs and boards without a device-mode controller do not run the gadget |
| Computer interface | Look for a new network interface with a `169.254.x.x` address after plugging in |

A `169.254.x.x` address is link-local. You do not need to set a static IP on your laptop. If discovery still does not find the device, add it manually with its link-local address.

## No cameras found

1. Check the camera is connected and powered.
2. On Linux, list video devices:

```bash
ls /dev/video*
```

3. If you use two identical cameras, give them distinct device names or UIDs.
4. Wait a few seconds after plugging in a camera. Synapse checks for USB camera changes while it is running, but some drivers still need a restart.
5. Check the camera is not already in use by another program.

Camera detection depends on the OS and driver. Some cameras expose multiple device nodes; try each one.

## Robot code sees no data

Work through this list in order:

1. **Team number** — The runtime must connect to the NetworkTables server at your team's address (`10.TE.AM.2`). Check the **Settings** page.
2. **Root table** — The runtime's **NetworkTable** value must match the name passed to `SynapseCamera`. The default is `Synapse`.
3. **Camera name** — The name passed to `SynapseCamera` must match the camera nickname in the dashboard.
4. **Pipeline type** — Call `getPipelineType()` or `isUsingPipeline(...)` and confirm it matches the result class you are decoding.
5. **Results published** — The runtime publishes an empty frame envelope when the pipeline finds nothing. If `getAllUnreadResults(...)` returns frames with empty `data`, the connection works but there is no detection yet. Check `hasResults` or the dashboard results panel.
6. **Network** — The robot controller and coprocessor must be on the same network and able to reach each other.

{% hint style="info" %}
If the runtime is in `--server` mode, it hosts its own NetworkTables server. Your robot code must connect to that server, not the robot controller.

If a connection is not established within about 10 seconds, the runtime logs a timeout warning and continues starting. Recheck the team number and network when you see that warning.
{% endhint %}

## AprilTags are not detected

| Cause | Fix |
| --- | --- |
| Wrong tag family | Match `tag_family` to your tags (`tag36h11` or `tag16h5`) |
| Tag too small or far away | Move closer, increase resolution, or lower `min_tag_px` |
| Blurry or dark image | Improve lighting, focus the lens, increase exposure |
| Crop excludes the tag | Check `crop_x` and `crop_y` |
| Tags rejected by detection filters | Tune `min_contrast`, `min_border_cells`, `sharpening`, and `max_hamming` |
| Wrong field map | Point **Field Map File** at the map for your field, or replace `deploy/fmap.json` |
| Tag ID excluded | Check `tag_filter` (an empty list accepts every tag) |

Start from the defaults and change one setting at a time.

## Robot pose is wrong or jittery

1. **Tag size** — `tag_size` must match the physical tag size in meters. The default `0.1651` is 6.5 inches.
2. **Calibration** — Calibrate at the resolution the pipeline uses.
3. **Field map** — The file selected by **Field Map File** (default `deploy/fmap.json`) must contain the tag IDs and poses for your field.
4. **Mount offset** — For robot pose, set `robotToCameraOffset` accurately. A few centimeters of error becomes a large field error.
5. **Single tag** — One tag gives an ambiguous pose. Prefer multiple tags, reject high `reprojection_error`, and fuse with odometry.

## Settings do not stick

- Press **Save** in the dashboard. Changing a value only updates the running pipeline.
- Deploys preserve the remote `config/` folder. A factory reset or import replaces it.
- If you import settings, use a `.zip` file. The picker also accepts `.json`, but only `.zip` is handled.
- If NetworkTables is writing the setting every loop, it can overwrite dashboard changes.

## Device discovery finds nothing

`device add` automatic mode and Synapse Manager send a UDP broadcast to port `45454`.

1. Confirm the runtime is running on the device.
2. Make sure your computer and the device are on the same subnet. Broadcasts do not cross routers.
3. Allow UDP port `45454` through any firewall on the computer or device.
4. If the device reports `127.0.0.1`, it could not determine its network address. Add it manually with its real IP.

## Deploy or install fails

| Symptom | Fix |
| --- | --- |
| `No .synapseproject file found` | Run the command from the project root that contains `.synapseproject` |
| SSH connection refused | Check the hostname, username, password, and network |
| `Host key for ... is not trusted` | Run `install` from a terminal and accept the fingerprint, or add the key to `~/.ssh/known_hosts` |
| `SSH host key ... does not match` | The device was reflashed or its IP was reused. Remove the old key with `ssh-keygen -R <device-ip>`, then run `install` again |
| `Passwordless sudo is not configured` | Run `sync <device>`; it adds `/etc/sudoers.d/<user>-nopasswd` |
| `Deployment archive not found` / `is empty` / `Invalid deployment archive` | The build is incomplete. Re-run `deploy` and check that `build/` is writable |
| `project.zip is missing required file(s): main.py` | Keep `main.py` at the project root |
| `synapse-runtime did not become active within 20s` | Check `journalctl -u synapse-runtime` on the device; the installer has already rolled back |
| `Sync failed; skipping deployment.` | Fix the sync error first; `install` will not deploy a project whose dependencies failed |
| Wrong device | Use `device list` to check nicknames, or `device add` to add another device |

Useful commands:

```bash
python -m synapse_installer install <device-nickname>
python -m synapse_installer sync <device-nickname>
python -m synapse_installer deploy --dry-run
```

The nickname is the key under `deploy` in `.synapseproject`. Pass it to `sync` and `install`, or leave it out to target every configured device. `deploy` without a name asks for confirmation unless you pass `--yes`.

If a deployment fails after the service was stopped, the installer restores the previous version from `~/.synapse-backup-*` and restarts it. Set `SYNAPSE_DEBUG=1` to print a full traceback.

## Simulation will not start

- Install Chrome or Chromium.
- Set `SYNAPSE_CHROME` to the executable path if auto-detection fails.
- Try a different ANGLE backend with `SYNAPSE_SIM_ANGLE=gl`.
- Enable `SYNAPSE_SIM_DEBUG=1` for more output.
- Make sure Vulkan or the chosen backend is installed on Linux.

See [Simulation](../usage/simulation.md) for details.

## Python import errors

| Error | Fix |
| --- | --- |
| `No module named synapse` | Install `synapsefrc` in the active environment |
| `No module named synapselib` | Install the Python SynapseLib from `synapse_lib/py` |
| Python version error | Use Python 3.11–3.14 |
| `No module named ntcore` | Install RobotPy or `pyntcore` |
| `No module named wpimath` | Install `robotpy_wpimath` |

Check which interpreter you are using:

```bash
python -c "import sys; print(sys.executable); print(sys.version)"
```

## Performance is poor

- Lower the pipeline resolution.
- Reduce `max_fps`.
- Disable recording when you do not need it.
- Lower `min_tag_px` only if smaller or more distant tags need to be detected; raising it improves speed.
- Check CPU and memory on the **Settings** page.
- On Windows, camera performance may be worse than on Linux. See [Known Issues](known-issues.md).

## Still stuck

- Search [GitHub issues](https://github.com/DanPeled/Synapse/issues).
- Open a new issue with logs and reproduction steps.
- Check [Known Issues](known-issues.md) before filing.

## Next steps

- [Known Issues](known-issues.md)
- [NetworkTables API](networktables-api.md)
- [Settings Page](../usage/built-in-pipelines-1/settings-page.md)
