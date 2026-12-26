# SPDX-FileCopyrightText: 2025 Dan Peled
# SPDX-FileCopyrightText: 2026 Dan Peled
#
# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import getpass
import json
import os
import threading
import traceback
from multiprocessing import Process
from pathlib import Path
from typing import Any, Dict, Final, List, Optional, Tuple, TypeAlias, cast

import psutil
from synapse.__version__ import SYNAPSE_VERSION
from synapse_net.devicenetworking import (
    NetworkingManager,
    StaticAddress,
    isPhysicalInterface,
)
from synapse_net.file_server import FileServer
from synapse_net.generated.messages.v1 import (
    DeviceInfoProto,
    LogLevelProto,
    MessageProto,
    MessageTypeProto,
    PipelineProto,
    PipelineTypeProto,
    RemovePipelineMessageProto,
    SetCameraRecordingStatusMessageProto,
    SetConnectionInfoProto,
    SetDefaultPipelineMessageProto,
    SetDisabledSettingsMessageProto,
    SetNetworkSettingsProto,
    SetPipelineIndexMessageProto,
    SetPipelineNameMessageProto,
    SetPipelineTypeMessageProto,
    SetPipleineSettingMessageProto,
)
from synapse_net.manager_discover import UDPDeviceResponder
from synapse_net.nt_client import NtClient, RemoteConnectionIP
from synapse_net.socketServer import (
    SocketEvent,
    WebSocketServer,
    assert_set,
    createMessage,
)
from synapse_net.ui_handle import UIHandle

from synapse_net import devicenetworking

from ..bcolors import MarkupColors
from ..hardware.deploy_dir import DeployDirectory
from ..hardware.deviceactions import reboot
from ..hardware.metrics import Platform
from ..log import err, info, logs, missingFeature, socketLog, warn
from ..stypes import (
    CameraID,
    CameraName,
    PipelineID,
    RecordingFilename,
    RecordingStatus,
    ResolutionString,
)
from ..util import getIP, resolveGenericArgument
from .camera.camera_handle import CameraHandle
from .camera_factory import CalibrationData
from .command_dispatcher import CommandDispatcher
from .config import Config, NetworkConfig
from .global_settings import GlobalSettings
from .lifecycle import ShutdownStack, joinThread
from .pipeline import Pipeline, pipelineToProto
from .runtime_handler import RuntimeManager
from .settings_api import (
    CameraSettings,
    cameraToProto,
    protoToSettingValue,
    settingsToProto,
    settingValueToProto,
)

kCalibrationImportDirectory: Final[str] = ".calibration_import"

MessageCommand: TypeAlias = Tuple[Any, MessageProto]


class Synapse:
    """
    handles the initialization and running of the Synapse runtime, including network setup and loading global settings.

        Attributes:
            runtime_handler (RuntimeManager): The handler responsible for managing the pipelines' lifecycles.
            settings_dict (dict): A dictionary containing the configuration settings loaded from the `settings.yml` file.
            nt_client (NtClient): The instance of NtClient used to manage the NetworkTables connection.
    """

    kInstance: "Synapse"

    def __init__(self, sendSettingsInNT: bool) -> None:
        self.runtimeHandler: RuntimeManager
        self.networkingManager = NetworkingManager()
        self.ntClient: NtClient = NtClient()
        self.fileServer: Optional[FileServer] = None
        self.websocket: WebSocketServer
        self.websocketThread: threading.Thread
        self.managerResponder: Optional[UDPDeviceResponder] = None
        self.managerResponderProcess: Optional[Process] = None
        self.__sendSettingsInNT: Final[bool] = sendSettingsInNT
        self._shutdownStack = ShutdownStack()
        self._commandDispatcher: Optional[CommandDispatcher[MessageCommand]] = None

    def init(
        self,
        runtimeHandler: RuntimeManager,
        configPath: Path,
    ) -> bool:
        self.__init_cmd_args()
        """
        Initializes the Synapse pipeline by loading configuration settings and setting up NetworkTables and global settings.

        Args:
            runtime_handler (RuntimeManager): The handler responsible for managing the pipeline's lifecycle.
            config_path (str, optional): The path to the configuration file. Defaults to "./config/settings.yml".

        Returns:
            bool: True if initialization was successful, False otherwise.
        """
        Synapse.kInstance = self

        DeployDirectory.setup(
            configPath.parent.parent / "deploy"
        )  # config is at project/config/settings.yml, go to ... which is project/

        platform = Platform.getCurrentPlatform()

        if platform.isWindows():
            os.system("cls")
        else:
            os.system("clear")

        if not self.__isHeadless:
            UIHandle.startUI()

        info(
            MarkupColors.bold(
                MarkupColors.okgreen(
                    "\n" + "=" * 20 + " Synapse Initialize Starting... " + "=" * 20
                )
            )
        )

        self.runtimeHandler = runtimeHandler
        self._shutdownStack.register("save worker", self.runtimeHandler.stopSaveWorker)
        self.setupRuntimeCallbacks()

        self._shutdownStack.register("networking", self.networkingManager.close)

        self.setupWebsocket()
        self._shutdownStack.register("websocket", self._stopWebsocket)

        self.fileServer = FileServer(configPath.parent.parent)
        self.fileServer.start()
        self._shutdownStack.register("file server", self._stopFileServer)

        if configPath.exists():
            ...
        else:
            info("No config file!")
            configPath.parent.mkdir(exist_ok=True)
            with open(configPath, "w") as _:
                ...
        try:
            config = Config()
            config.load(filePath=configPath)
            self.runtimeHandler.networkSettings = config.network

            if (
                config.network.ip is not None
                and config.network.networkInterface is not None
            ):
                staticAddress = StaticAddress.parse(
                    config.network.networkInterface,
                    config.network.ip,
                    config.network.prefixLength,
                )
                if staticAddress is not None:
                    self.networkingManager.setStaticAddress(staticAddress)
                else:
                    err(
                        "Ignoring invalid static IP in the config: "
                        f"{config.network.ip}/{config.network.prefixLength} "
                        f"on {config.network.networkInterface}"
                    )

            # Load the settings from the config file
            settings: dict = config.getConfigMap()
            self.settings_dict = settings

            global_settings = {}
            if "global" in settings:
                global_settings = settings["global"]
            if not GlobalSettings.setup(global_settings):
                raise Exception("Global settings setup failed")

            # Initialize NetworkTables

            info(
                f"Network Config:\n  Team Number: {config.network.teamNumber}\n  Name: {config.network.name}\n  Is Server: {self.__isServer}\n  Is Sim: {self.__isSim}"
            )

            self.managerResponder = UDPDeviceResponder(
                config.network.name,
                getpass.getuser(),
                config.network.teamNumber,
                SYNAPSE_VERSION,
            )

            self.managerResponderProcess = Process(
                target=self.managerResponder.run,
                daemon=True,  # auto-kill when main process exits
            )

            self.managerResponderProcess.start()
            self._shutdownStack.register("device responder", self._stopManagerResponder)

            self._shutdownStack.register("network tables", self._stopNetworkTables)
            nt_good = self.__init_networktables(config.network)
            if nt_good:
                self._shutdownStack.register("runtime", self._stopRuntime)
                if self.__isSim:
                    from synapse_sim.setup import installSimulation

                    installSimulation(self.runtimeHandler)
                self.runtimeHandler.setup(Path(os.getcwd()), self.__sendSettingsInNT)
            else:
                err(
                    f"Something went wrong while setting up networktables with params: {config.network}"
                )
                return False

            # Setup global settings
        except Exception as error:
            errString = "".join(
                traceback.format_exception(type(error), error, error.__traceback__)
            )
            info(
                f"Something went wrong while reading settings config file. {errString}"
            )
            raise error
        return True

    def __init_networktables(self, settings: NetworkConfig) -> bool:
        """
        Initializes the NetworkTables client with the provided settings.

        Args:
            settings (dict): A dictionary containing the NetworkTables settings such as `server_ip`, `name`, and `server` status.

        Returns:
            bool: True if NetworkTables was successfully initialized, False otherwise.
        """
        setup_good = self.ntClient.setup(
            teamNumber=settings.teamNumber,
            name=settings.name,
            isServer=self.__isServer,
            isSim=self.__isSim,
        )

        return setup_good

    def __init_cmd_args(self) -> None:
        import argparse

        parser = argparse.ArgumentParser()
        parser.add_argument("--server", action="store_true", help="Run in server mode")
        parser.add_argument("--sim", action="store_true", help="Run in sim mode")
        parser.add_argument(
            "--headless", action="store_true", help="Run in headless mode"
        )
        args = parser.parse_args()

        if args.server:
            self.__isServer = True
        else:
            self.__isServer = False
        if args.sim:
            self.__isSim = True
        else:
            self.__isSim = False
        if args.headless:
            self.__isHeadless = True
        else:
            self.__isHeadless = False

    def run(self) -> None:
        """
        Starts the pipeline by loading the settings and executing the pipeline handler.

        This method is responsible for running the pipeline after it has been initialized.
        """
        self.runtimeHandler.run()

    def setupWebsocket(self) -> None:
        self.websocket = WebSocketServer("0.0.0.0", 8765)

        # Create a new asyncio event loop for the websocket thread
        new_loop = asyncio.new_event_loop()
        self.websocket.loop = new_loop  # store for shutdown

        # All command handlers run on one FIFO worker. The websocket loop only
        # parses and enqueues messages, so blocking commands cannot stall UI
        # sends or other clients.
        self._ensureCommandDispatcher()
        self._shutdownStack.register("command dispatcher", self._stopCommandDispatcher)

        @self.websocket.on(SocketEvent.kConnect)
        async def on_connect(ws):
            def buildDeviceInfo() -> DeviceInfoProto:
                deviceInfo = DeviceInfoProto(
                    ip=getIP(),
                    version=SYNAPSE_VERSION,
                    platform=Platform.getCurrentPlatform().getOSType().value,
                    hostname=self.runtimeHandler.networkSettings.hostname,
                )
                try:
                    deviceInfo.network_interfaces.extend(psutil.net_if_addrs().keys())
                except Exception:
                    pass
                return deviceInfo

            def buildInitialMessages() -> List[bytes]:
                messages: List[bytes] = []

                pipeline_bindings = getattr(
                    self.runtimeHandler.pipelineHandler,
                    "pipelineInstanceBindings",
                    {},
                )
                for cameraid, pipelines in pipeline_bindings.items():
                    for id, pipeline in pipelines.items():
                        try:
                            messages.append(
                                createMessage(
                                    MessageTypeProto.ADD_PIPELINE,
                                    pipelineToProto(pipeline, id, cameraid),
                                )
                            )
                        except Exception:
                            continue

                typeMessages: List[PipelineTypeProto] = []
                pipeline_types = getattr(
                    self.runtimeHandler.pipelineHandler, "pipelineTypesViaName", {}
                )
                for typename, typecls in pipeline_types.items():
                    try:
                        settingType = resolveGenericArgument(typecls)
                        if settingType:
                            settings = settingType({})
                            settingsProto = settingsToProto(settings, typename)
                            typeMessages.append(
                                PipelineTypeProto(type=typename, settings=settingsProto)
                            )
                    except Exception:
                        continue

                messages.append(
                    MessageProto(
                        MessageTypeProto.SEND_PIPELINE_TYPES,
                        pipeline_type_info=typeMessages,
                    ).SerializeToString()
                )

                camera_handles = getattr(
                    self.runtimeHandler.cameraHandler, "cameraHandles", {}
                )
                camera_configs = getattr(
                    self.runtimeHandler.cameraHandler, "cameraConfigBindings", {}
                )
                pipeline_bindings_map = getattr(
                    self.runtimeHandler, "pipelineBindings", {}
                )
                default_pipes = getattr(
                    self.runtimeHandler.pipelineHandler, "defaultPipelineIndexes", {}
                )
                for id, handle in camera_handles.items():
                    try:
                        msg = cameraToProto(
                            id,
                            handle.name,
                            handle.camera,
                            pipeline_bindings_map.get(id, 0),
                            default_pipes.get(id, -1),
                            handle.stream,
                            camera_configs[id].id if id in camera_configs else "",
                        )
                        messages.append(createMessage(MessageTypeProto.ADD_CAMERA, msg))
                    except Exception:
                        continue

                for id, config in camera_configs.items():
                    try:
                        calibrations = getattr(config, "calibration", {}) or {}
                        for calib in calibrations.values():
                            messages.append(
                                MessageProto(
                                    type=MessageTypeProto.CALIBRATION_DATA,
                                    calibration_data=calib.toProto(id),
                                ).SerializeToString()
                            )
                    except Exception:
                        continue

                for log_ in tuple(logs):
                    try:
                        messages.append(createMessage(MessageTypeProto.LOG, log_))
                    except Exception:
                        continue

                return messages

            try:
                if self.ntClient:
                    connected = await asyncio.to_thread(
                        lambda: self.ntClient.nt_inst.isConnected()
                    )
                    await self.websocket.sendToClient(
                        ws,
                        createMessage(
                            MessageTypeProto.SET_DEVICE_CONNECTION_STATUS,
                            SetConnectionInfoProto(
                                connected_to_networktables=connected
                            ),
                        ),
                    )

                deviceInfo = await asyncio.to_thread(buildDeviceInfo)

                await self.websocket.sendToClient(
                    ws,
                    createMessage(
                        MessageTypeProto.SET_NETWORK_SETTINGS,
                        self.runtimeHandler.networkSettings.toProto(),
                    ),
                )

                await self.websocket.sendToClient(
                    ws,
                    createMessage(MessageTypeProto.SEND_DEVICE_INFO, deviceInfo),
                )

                # Blocking Event.wait must not run on the websocket loop.
                await asyncio.to_thread(self.runtimeHandler.setupEvent.wait)

                # Serializing the initial snapshot can touch cameras, settings
                # and logs; build it off-loop and only send on the loop.
                for message in await asyncio.to_thread(buildInitialMessages):
                    await self.websocket.sendToClient(ws, message)
            except Exception as e:
                await asyncio.to_thread(err, f"Error in websocket on_connect: {e}")

        @self.websocket.on(SocketEvent.kMessage)
        async def on_message(ws, msg):
            self.queueMessage(ws, msg)

        @self.websocket.on(SocketEvent.kError)
        async def on_error(ws, error_msg):
            await asyncio.to_thread(
                err, f"Socket: {getattr(ws, 'remote_address', 'unknown')}: {error_msg}"
            )

        def start_loop(loop):
            asyncio.set_event_loop(loop)
            loop.run_forever()

        # Create daemon thread so it won't block process exit
        self.websocketThread = threading.Thread(
            target=start_loop, args=(new_loop,), daemon=True
        )
        self.websocketThread.start()

        async def run_server():
            await self.websocket.start()

        # Schedule the websocket server start coroutine in the new event loop
        asyncio.run_coroutine_threadsafe(run_server(), new_loop)

        info("WebSocket server started on ws://localhost:8765")

    def shutdown(self) -> None:
        """Stop the runtime and release all resources exactly once."""
        self._shutdownStack.shutdown()

    def cleanup(self) -> None:
        """Backward-compatible alias for :meth:`shutdown`."""
        self.shutdown()

    def close(self) -> None:
        """Backward-compatible alias for :meth:`shutdown`."""
        self.shutdown()

    def _stopRuntime(self) -> None:
        runtimeHandler = getattr(self, "runtimeHandler", None)
        if runtimeHandler is not None:
            runtimeHandler.cleanup()

    def _stopNetworkTables(self) -> None:
        if NtClient.INSTANCE is not None:
            NtClient.INSTANCE.cleanup()

    def _stopManagerResponder(self) -> None:
        process = self.managerResponderProcess
        if process is None:
            return

        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=1)
        self.managerResponderProcess = None

    def _stopFileServer(self) -> None:
        if self.fileServer is not None:
            self.fileServer.stop()
            self.fileServer = None

    def _stopWebsocket(self) -> None:
        websocket = getattr(self, "websocket", None)
        loop = websocket.loop if websocket is not None else None
        websocketThread = getattr(self, "websocketThread", None)

        if websocket is not None and loop is not None and loop.is_running():
            if threading.current_thread() is websocketThread:
                # Shutdown was requested from the websocket thread (for
                # example a restart message). Blocking on the loop from here
                # would deadlock, so close the server on the loop and let the
                # thread stop itself.
                async def closeAndStop() -> None:
                    try:
                        await websocket.close()
                    finally:
                        loop.stop()

                asyncio.run_coroutine_threadsafe(closeAndStop(), loop)
                WebSocketServer.kInstance = None
                return

            future = asyncio.run_coroutine_threadsafe(websocket.close(), loop)
            try:
                future.result(timeout=5)
            except Exception as error:
                err(f"Error while closing websocket: {error}")
            finally:
                loop.call_soon_threadsafe(loop.stop)

        joinThread(websocketThread, "WebSocket", timeout=5)
        WebSocketServer.kInstance = None

    def setupRuntimeCallbacks(self):
        def onAddPipeline(id: PipelineID, inst: Pipeline, cameraid: CameraID) -> None:
            pipelineProto = pipelineToProto(inst, id, cameraid)

            Synapse.kInstance.websocket.sendToAllSync(
                createMessage(MessageTypeProto.ADD_PIPELINE, pipelineProto)
            )

        def onAddCamera(cameraid: CameraID, name: str, handle: CameraHandle) -> None:
            cameraProto = cameraToProto(
                cameraid,
                name,
                handle.camera,
                self.runtimeHandler.pipelineBindings.get(cameraid, 0),
                self.runtimeHandler.pipelineHandler.defaultPipelineIndexes.get(
                    cameraid, 0
                ),
                handle.stream,
                self.runtimeHandler.cameraHandler.cameraConfigBindings[cameraid].id,
            )

            Synapse.kInstance.websocket.sendToAllSync(
                createMessage(MessageTypeProto.ADD_CAMERA, cameraProto)
            )

        def onCameraStreamChanged(cameraIndex: CameraID, handle: CameraHandle) -> None:
            # CSCore publishes streams asynchronously. Send an ADD_CAMERA update
            # when the URL arrives without re-running camera setup callbacks.
            config = self.runtimeHandler.cameraHandler.cameraConfigBindings.get(
                cameraIndex
            )
            cameraMsg = cameraToProto(
                cameraIndex,
                handle.name,
                handle.camera,
                self.runtimeHandler.pipelineBindings.get(cameraIndex, 0),
                self.runtimeHandler.pipelineHandler.defaultPipelineIndexes.get(
                    cameraIndex, 0
                ),
                handle.stream,
                config.id if config is not None else "",
            )
            self.websocket.sendToAllSync(
                createMessage(MessageTypeProto.ADD_CAMERA, cameraMsg)
            )

        def onSettingChangedInNt(
            setting: str, value: Any, cameraIndex: CameraID
        ) -> None:
            pipelineIndex = Synapse.kInstance.runtimeHandler.pipelineBindings[
                cameraIndex
            ]
            setSettingProto: SetPipleineSettingMessageProto = (
                SetPipleineSettingMessageProto(
                    setting=setting,
                    value=settingValueToProto(value),
                    pipeline_index=pipelineIndex,
                    cameraid=cameraIndex,
                )
            )

            def buildMessage() -> bytes:
                return createMessage(MessageTypeProto.SET_SETTING, setSettingProto)

            Synapse.kInstance.websocket.sendToAllSync(
                buildMessage,
                coalesce_key=("setting", cameraIndex, pipelineIndex, setting),
            )

        def onPipelineIndexChangedInNt(
            pipelineIndex: PipelineID, cameraIndex: CameraID
        ) -> None:
            setPipelineIndexProto: SetPipelineIndexMessageProto = (
                SetPipelineIndexMessageProto(
                    pipeline_index=pipelineIndex, camera_index=cameraIndex
                )
            )

            msg = createMessage(
                MessageTypeProto.SET_PIPELINE_INDEX, setPipelineIndexProto
            )

            Synapse.kInstance.websocket.sendToAllSync(msg)

        def onDefaultPipelineSet(pipelineIndex: PipelineID, cameraIndex: CameraID):
            handle: Optional[CameraHandle] = (
                Synapse.kInstance.runtimeHandler.cameraHandler.getCameraHandle(
                    cameraIndex
                )
            )
            if handle:
                cameraMsg = cameraToProto(
                    cameraIndex,
                    handle.name,
                    handle.camera,
                    pipelineIndex=self.runtimeHandler.pipelineBindings[cameraIndex],
                    defaultPipeline=pipelineIndex,
                    stream=handle.stream,
                    kind=self.runtimeHandler.cameraHandler.cameraConfigBindings[
                        cameraIndex
                    ].id,
                )
                msg = createMessage(MessageTypeProto.ADD_CAMERA, cameraMsg)

                Synapse.kInstance.websocket.sendToAllSync(msg)

        def onCameraRename(cameraIndex: CameraID, newName: CameraName):
            handle = self.runtimeHandler.cameraHandler.cameraHandles[cameraIndex]
            cameraMsg = cameraToProto(
                cameraIndex,
                handle.name,
                handle.camera,
                pipelineIndex=self.runtimeHandler.pipelineBindings[cameraIndex],
                defaultPipeline=self.runtimeHandler.pipelineHandler.defaultPipelineIndexes[
                    cameraIndex
                ],
                stream=handle.stream,
                kind=self.runtimeHandler.cameraHandler.cameraConfigBindings[
                    cameraIndex
                ].id,
            )
            msg = createMessage(MessageTypeProto.ADD_CAMERA, cameraMsg)
            self.websocket.sendToAllSync(msg)
            self.runtimeHandler.save()

        def onCameraRecordingStatusChanged(
            cameraIndex: CameraID, status: RecordingStatus, filename: RecordingFilename
        ) -> None:
            msg = createMessage(
                MessageTypeProto.SET_CAMERA_RECORDING_STATUS,
                SetCameraRecordingStatusMessageProto(
                    record=status, camera_index=cameraIndex
                ),
            )

            self.websocket.sendToAllSync(msg)

        def onConnect(ip: RemoteConnectionIP) -> None:
            connectionDetails = SetConnectionInfoProto(connected_to_networktables=True)

            self.websocket.sendToAllSync(
                createMessage(
                    MessageTypeProto.SET_DEVICE_CONNECTION_STATUS, connectionDetails
                ),
            )

        def onDisconnect(ip: RemoteConnectionIP) -> None:
            connectionDetails = SetConnectionInfoProto(connected_to_networktables=False)

            self.websocket.sendToAllSync(
                createMessage(
                    MessageTypeProto.SET_DEVICE_CONNECTION_STATUS, connectionDetails
                ),
            )

        self.runtimeHandler.onSaveError.add(self._reportSaveFailure)

        self.runtimeHandler.pipelineHandler.onAddPipeline.add(onAddPipeline)
        self.runtimeHandler.cameraHandler.onAddCamera.add(onAddCamera)
        self.runtimeHandler.cameraHandler.onCameraStreamChanged.add(
            onCameraStreamChanged
        )
        self._lastDisabledSettings: Dict[
            Tuple[CameraID, PipelineID, int], List[str]
        ] = {}

        def onSettingChanged(
            prop: str,
            value: Any,
            cameraIndex: CameraID,
            pipelineIndex: Optional[PipelineID] = None,
        ) -> None:
            targetIndex = (
                self.runtimeHandler.pipelineBindings.get(cameraIndex)
                if pipelineIndex is None
                else pipelineIndex
            )
            if targetIndex is None:
                return
            pipeline = self.runtimeHandler.pipelineHandler.getPipeline(
                targetIndex, cameraIndex
            )
            if pipeline is None:
                return

            disabled = set(pipeline.settings.getAPI().getDisabledSettings())
            cameraSettings = pipeline.getCameraSettings()
            if cameraSettings:
                disabled.update(cameraSettings.getAPI().getDisabledSettings())
            disabledList = sorted(disabled)

            # Include the pipeline instance so switching pipeline types or
            # recreating a pipeline cannot leave a stale cached state.
            key = (cameraIndex, targetIndex, id(pipeline))
            if self._lastDisabledSettings.get(key) == disabledList:
                return
            self._lastDisabledSettings[key] = disabledList
            self.websocket.sendToAllSync(
                createMessage(
                    MessageTypeProto.SET_DISABLED_SETTINGS,
                    SetDisabledSettingsMessageProto(
                        pipeline_index=targetIndex,
                        cameraid=cameraIndex,
                        disabled_settings=disabledList,
                    ),
                )
            )

        self.runtimeHandler.onSettingChanged.add(onSettingChanged)
        self.runtimeHandler.onSettingChangedFromNT.add(onSettingChangedInNt)
        self.runtimeHandler.onPipelineChanged.add(onPipelineIndexChangedInNt)
        self.runtimeHandler.pipelineHandler.onDefaultPipelineSet.add(
            onDefaultPipelineSet
        )
        self.runtimeHandler.cameraHandler.onRenameCamera.add(onCameraRename)
        self.runtimeHandler.cameraHandler.onRecordingStatusChanged.add(
            onCameraRecordingStatusChanged
        )
        self.ntClient.onConnect.add(onConnect)
        self.ntClient.onDisconnect.add(onDisconnect)

    def importCalibration(
        self,
        cameraIndex: CameraID,
        filePath: str,
        resolution: Optional[ResolutionString] = None,
    ) -> bool:
        """Imports a CalibDB/WPIcal calibration JSON uploaded to the file server.

        Args:
            cameraIndex: Camera whose calibration should be replaced.
            filePath: Uploaded file path, relative to the file server root.
            resolution: Optional resolution to use when the JSON has no image size.

        Returns:
            True if the calibration was imported and saved, otherwise False.
        """
        cameraConfigs = self.runtimeHandler.cameraHandler.cameraConfigBindings
        cameraConfig = cameraConfigs.get(cameraIndex)
        if cameraConfig is None:
            err(f"Cannot import calibration for unknown camera #{cameraIndex}")
            return False

        root = Config.getInstance().path.parent.parent.resolve()
        candidate = (root / filePath.lstrip("/\\")).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            err(f"Calibration import file does not exist: {filePath}")
            return False

        try:
            with open(candidate, encoding="utf-8") as file:
                data = json.load(file)

            fallbackResolution = resolution or self.getCalibrationResolution(
                cameraIndex
            )
            calibration, resolutionKey = CalibrationData.fromCalibDbJson(
                data, fallbackResolution
            )

            cameraConfig.calibration[resolutionKey] = calibration
            self.runtimeHandler.save()
            self.websocket.sendToAllSync(
                createMessage(
                    MessageTypeProto.CALIBRATION_DATA,
                    calibration.toProto(cameraIndex),
                )
            )
            info(f"Imported calibration for camera #{cameraIndex} at {resolutionKey}")
            return True
        except (OSError, ValueError) as error:
            err(f"Failed to import calibration for camera #{cameraIndex}: {error}")
            return False
        finally:
            # Only clean up files uploaded to the dedicated import directory.
            if candidate.is_relative_to(root / kCalibrationImportDirectory):
                candidate.unlink(missing_ok=True)

    def getCalibrationResolution(
        self, cameraIndex: CameraID
    ) -> Optional[ResolutionString]:
        """Returns the current resolution for a camera, if one can be determined."""
        pipelineIndex = self.runtimeHandler.pipelineBindings.get(cameraIndex)
        if pipelineIndex is not None:
            pipeline = self.runtimeHandler.pipelineHandler.getPipeline(
                pipelineIndex, cameraIndex
            )
            if pipeline is not None:
                resolution = pipeline.getCameraSetting(CameraSettings.resolution)
                if resolution:
                    return resolution

        cameraConfig = self.runtimeHandler.cameraHandler.cameraConfigBindings.get(
            cameraIndex
        )
        if cameraConfig is not None:
            return f"{cameraConfig.streamRes[0]}x{cameraConfig.streamRes[1]}"

        return None

    def _ensureCommandDispatcher(self) -> "CommandDispatcher[MessageCommand]":
        dispatcher = self._commandDispatcher
        if dispatcher is None:
            dispatcher = CommandDispatcher[MessageCommand](
                lambda command: self.handleMessage(*command),
                self._reportCommandError,
            )
            dispatcher.start()
            self._commandDispatcher = dispatcher
        return dispatcher

    def _stopCommandDispatcher(self) -> None:
        dispatcher = self._commandDispatcher
        if dispatcher is not None:
            dispatcher.stop()
            self._commandDispatcher = None

    def _reportParseError(self, error: Exception) -> None:
        # Called on the websocket loop: only queue a status log, never touch
        # log files or other blocking resources here.
        errString = "Could not parse websocket message:\n" + "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        socketLog(errString, cast(LogLevelProto, LogLevelProto.ERROR), self.websocket)

    def _reportCommandError(self, error: Exception) -> None:
        errString = "Failed to handle websocket command:\n" + "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        err(errString)

    def _reportSaveFailure(self, error: Exception) -> None:
        errString = "Failed to save Synapse settings:\n" + "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        err(errString)

    def queueMessage(self, ws: Any, msg: Any) -> None:
        """Parse on the websocket loop and enqueue the blocking handler."""
        try:
            msgObj = MessageProto().parse(msg)
        except Exception as error:
            self._reportParseError(error)
            return

        self._ensureCommandDispatcher().submit((ws, msgObj))

    def onMessage(self, ws, msg) -> None:
        """Synchronous entry point retained for non-websocket callers."""
        try:
            msgObj = MessageProto().parse(msg)
        except Exception as error:
            self._reportParseError(error)
            return
        self.handleMessage(ws, msgObj)

    def handleMessage(self, ws, msgObj: MessageProto) -> None:
        msgType = msgObj.type

        if msgType == MessageTypeProto.SET_SETTING:
            assert_set(msgObj.set_pipeline_setting)
            setSettingMSG: SetPipleineSettingMessageProto = msgObj.set_pipeline_setting

            pipeline: Optional[Pipeline] = (
                self.runtimeHandler.pipelineHandler.getPipeline(
                    setSettingMSG.pipeline_index, setSettingMSG.cameraid
                )
            )

            if pipeline is not None:
                val = protoToSettingValue(setSettingMSG.value)
                self.runtimeHandler.updateSetting(
                    setSettingMSG.setting,
                    setSettingMSG.cameraid,
                    val,
                    pipelineIndex=setSettingMSG.pipeline_index,
                )
            else:
                err(
                    f"Attempted to set setting on non-existing pipeline (id={setSettingMSG.pipeline_index}, cameraid={setSettingMSG.cameraid})"
                )
        elif msgType == MessageTypeProto.SET_TYPE_FOR_PIPELINE:
            assert_set(msgObj.set_pipeline_type)
            setTypeMSG: SetPipelineTypeMessageProto = msgObj.set_pipeline_type
            cameraIndex = setTypeMSG.cameraid
            pipelineIndex = setTypeMSG.pipeline_index
            previous = self.runtimeHandler.pipelineHandler.getPipeline(
                pipelineIndex, cameraIndex
            )
            changed = self.runtimeHandler.pipelineHandler.setPipelineType(
                pipelineIndex, cameraIndex, setTypeMSG.new_type
            )
            if changed is not None:
                disabledCache = getattr(self, "_lastDisabledSettings", None)
                if disabledCache is not None and previous is not None:
                    for key in [k for k in disabledCache if k[2] == id(previous)]:
                        disabledCache.pop(key, None)
                if (
                    self.runtimeHandler.pipelineBindings.get(cameraIndex)
                    == pipelineIndex
                ):
                    self.runtimeHandler.setPipelineByIndex(cameraIndex, pipelineIndex)
                self.runtimeHandler.save()
        elif msgType == MessageTypeProto.SET_PIPELINE_INDEX:
            assert_set(msgObj.set_pipeline_index)
            setPipeIndexMSG: SetPipelineIndexMessageProto = msgObj.set_pipeline_index
            self.runtimeHandler.setPipelineByIndex(
                cameraIndex=setPipeIndexMSG.camera_index,
                pipelineIndex=setPipeIndexMSG.pipeline_index,
            )
        elif msgType == MessageTypeProto.SET_PIPELINE_NAME:
            assert_set(msgObj.set_pipeline_name)
            setPipelineNameMsg: SetPipelineNameMessageProto = msgObj.set_pipeline_name
            pipeline: Optional[Pipeline] = (
                self.runtimeHandler.pipelineHandler.getPipeline(
                    setPipelineNameMsg.pipeline_index, setPipelineNameMsg.cameraid
                )
            )
            if pipeline is not None:
                pipeline.name = setPipelineNameMsg.name
                info(
                    f"Changed name for pipeline #{setPipelineNameMsg.pipeline_index} to `{setPipelineNameMsg.name}`"
                )

                response: bytes = createMessage(
                    MessageTypeProto.SET_PIPELINE_NAME,
                    SetPipelineNameMessageProto(
                        pipeline_index=setPipelineNameMsg.pipeline_index,
                        name=pipeline.name,
                    ),
                )

                Synapse.kInstance.websocket.sendToAllSync(response)
            else:
                err(
                    f'Attempted name modification ("{setPipelineNameMsg.name}") for non-existing pipeline in index: {setPipelineNameMsg.pipeline_index}'
                )
        elif msgType == MessageTypeProto.ADD_PIPELINE:
            assert_set(msgObj.pipeline_info)
            addPipelineMsg: PipelineProto = msgObj.pipeline_info
            if addPipelineMsg.type is not None and (
                addPipelineMsg.type
                in self.runtimeHandler.pipelineHandler.pipelineTypesViaName.keys()
            ):
                self.runtimeHandler.pipelineHandler.addPipeline(
                    index=addPipelineMsg.index,
                    name=addPipelineMsg.name,
                    typename=addPipelineMsg.type,
                    cameraid=addPipelineMsg.cameraid,
                    settings={
                        key: protoToSettingValue(valueProto)
                        for key, valueProto in addPipelineMsg.settings_values.items()
                    },
                )

                pipeline = self.runtimeHandler.pipelineHandler.getPipeline(
                    addPipelineMsg.index, addPipelineMsg.cameraid
                )
                if pipeline is not None:
                    handle = self.runtimeHandler.cameraHandler.getCameraHandle(
                        addPipelineMsg.cameraid
                    )
                    assert handle is not None

                    pipeline.bind(addPipelineMsg.cameraid, handle.camera)
            else:
                err(
                    f"Cannot add pipeline of type {addPipelineMsg.type}, it is an invalid typename"
                )
        elif msgType == MessageTypeProto.DELETE_PIPELINE:
            assert_set(msgObj.remove_pipeline)
            removePipelineMessage: RemovePipelineMessageProto = msgObj.remove_pipeline
            self.runtimeHandler.pipelineHandler.removePipeline(
                removePipelineMessage.remove_pipeline_index,
                removePipelineMessage.cameraid,
            )
        elif msgType == MessageTypeProto.SET_DEFAULT_PIPELINE:
            assert_set(msgObj.set_default_pipeline)
            defaultPipelineMsg: SetDefaultPipelineMessageProto = (
                msgObj.set_default_pipeline
            )
            self.runtimeHandler.pipelineHandler.setDefaultPipeline(
                cameraIndex=defaultPipelineMsg.camera_index,
                pipelineIndex=defaultPipelineMsg.pipeline_index,
            )
        elif msgType == MessageTypeProto.SAVE:
            self.runtimeHandler.save()
        elif msgType == MessageTypeProto.SET_NETWORK_SETTINGS:
            assert_set(msgObj.set_network_settings)
            networkSettings: SetNetworkSettingsProto = msgObj.set_network_settings
            self.setNetworkSettings(networkSettings)
        elif msgType == MessageTypeProto.REBOOT:
            reboot()
        elif msgType == MessageTypeProto.FORMAT:
            # Ensure a debounced save cannot recreate the file we are deleting.
            self.runtimeHandler.cancelPendingSaves()
            configFilePath = Config.getInstance().path
            os.remove(configFilePath)
            warn("Config file deleted! all settings will be lost")
            self.close()
            reboot()
        elif msgType == MessageTypeProto.RESTART_SYNAPSE:
            warn(
                "Attempting to restart Synapse, may cause some unexpected results\nCurrently works only for robot coprocessors"
            )
            self.close()
        elif msgType == MessageTypeProto.RENAME_CAMERA:
            assert_set(msgObj.rename_camera)
            renameCameraMsg = msgObj.rename_camera

            self.runtimeHandler.cameraHandler.renameCamera(
                renameCameraMsg.camera_index, renameCameraMsg.new_name
            )
        elif msgType == MessageTypeProto.DELETE_CALIBRATION:
            assert_set(msgObj.delete_calibration)
            deleteCalibrationMsg = msgObj.delete_calibration

            if (
                deleteCalibrationMsg.camera_index
                in self.runtimeHandler.cameraHandler.cameraConfigBindings
            ):
                self.runtimeHandler.cameraHandler.cameraConfigBindings[
                    deleteCalibrationMsg.camera_index
                ].calibration.pop(deleteCalibrationMsg.resolution)

                # TODO Send back delete message to let the client know its been deleted
        elif msgType == MessageTypeProto.IMPORT_CALIBRATION:
            assert_set(msgObj.import_calibration)
            importCalibrationMsg = msgObj.import_calibration

            self.importCalibration(
                importCalibrationMsg.camera_index,
                importCalibrationMsg.file_path,
                importCalibrationMsg.resolution or None,
            )
        elif msgType == MessageTypeProto.SET_CAMERA_RECORDING_STATUS:
            assert_set(msgObj.set_camera_recording_status)

            setRecordingStatusMsg = msgObj.set_camera_recording_status

            self.runtimeHandler.cameraHandler.setRecordingStatus(
                setRecordingStatusMsg.camera_index, setRecordingStatusMsg.record
            )

    def setNetworkSettings(self, networkSettings: SetNetworkSettingsProto) -> None:
        if Platform.getCurrentPlatform().isLinux():
            network_interfaces = [
                name
                for name in psutil.net_if_addrs().keys()
                if isPhysicalInterface(name)
            ]

            staticIp = (networkSettings.ip or "").strip()
            if staticIp in ("", "NULL"):
                # Disabling the static address must not disable DHCP.
                if self.networkingManager.removeStaticAddress():
                    self.runtimeHandler.networkSettings.ip = None
                    self.runtimeHandler.networkSettings.networkInterface = None
            else:
                prefixLength = int(networkSettings.prefix_length) or 24
                if networkSettings.network_interface not in network_interfaces:
                    err(
                        "Invalid network interface "
                        f"{networkSettings.network_interface!r}. Choose one of: "
                        f"{', '.join(sorted(network_interfaces))}"
                    )
                else:
                    staticAddress = StaticAddress.parse(
                        networkSettings.network_interface,
                        staticIp,
                        prefixLength,
                    )
                    if staticAddress is None:
                        err(
                            f"Invalid static IPv4 address {staticIp}/{prefixLength}. "
                            "Use a host address such as 10.12.34.11/24."
                        )
                    elif self.networkingManager.setStaticAddress(staticAddress):
                        self.runtimeHandler.networkSettings.ip = staticAddress.address
                        self.runtimeHandler.networkSettings.networkInterface = (
                            staticAddress.interface
                        )
                        self.runtimeHandler.networkSettings.prefixLength = (
                            staticAddress.prefixLength
                        )
                    else:
                        err(
                            f"Could not apply static IP {staticAddress.cidr} on "
                            f"{staticAddress.interface}"
                        )

            hostname = (networkSettings.hostname or "").strip()
            if hostname:
                self.runtimeHandler.networkSettings.hostname = hostname
                devicenetworking.setHostname(hostname)
            else:
                err("Empty hostname isn't allowed!")
        else:
            missingFeature(
                "Non-Linux systems network and system settings modification isn't supported at the time"
            )

        self.runtimeHandler.networkSettings.teamNumber = networkSettings.team_number
        self.runtimeHandler.networkSettings.name = networkSettings.network_table
        self.ntClient.NT_TABLE = networkSettings.network_table
        warn(
            "Changes to team number and NetworkTables config will only take affect after restarting the runtime"
        )
        self.runtimeHandler.save()

    @staticmethod
    def createAndRunRuntime(root: Path, sendSettingsInNT: bool = False) -> None:
        """Create and run a Synapse runtime, always shutting it down on exit."""
        handler = RuntimeManager(root)
        synapse = Synapse(sendSettingsInNT)
        try:
            if synapse.init(handler, root / "config" / "settings.yml"):
                synapse.run()
        except KeyboardInterrupt:
            info("Synapse interrupted. Shutting down...")
        finally:
            synapse.shutdown()
