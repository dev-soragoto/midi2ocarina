# midi2ocarina

[English](#english) · [简体中文](#简体中文)

## English

Play the ocarina in *The Legend of Zelda: Ocarina of Time* for Nintendo Switch 2 with a BLE MIDI keyboard.

### Requirements

- Tested on a HackberryPi CM5 with Raspberry Pi OS / Debian 13 ARM64, system Python 3.13.5, BlueZ 5.82, and NUXBT 3.3.8.

- System Python **3.13+** compiled with `AF_BLUETOOTH`, plus `uv` and NUXBT's Linux build dependencies (for source packages such as `dbus-python` and `pygobject`).

- The script currently uses `hci0` and a Broadcom HCI command to temporarily change its Bluetooth address. It needs `sudo`, `systemctl`, the BlueZ tools `hciconfig` and `hcitool`, and the enabled NUXBT BlueZ override. [NUXBT installation & Bluetooth setup](https://github.com/hannahbee91/nuxbt#bluetooth-permissions)

### Run and play

```sh
uv sync --locked --python /usr/bin/python3 --no-python-downloads
sudo .venv/bin/nuxbt toggle
sudo .venv/bin/python main.py
```

1. On Switch 2, open **Controllers → Change Grip/Order** and wait for the Pro Controller to connect.
2. Press **P** in the terminal to scan for devices advertising the BLE MIDI service. Select one with **↑ / ↓** and press **Enter**. Press **S** to rescan or **Esc** to go back.
3. Open the game and start your performance.

| Terminal keys | Controller input |
| --- | --- |
| WASD | Left stick |
| Arrow keys | Right stick |
| G / V / N / B | D-pad up / left / right / down |
| I / J / K / L | X / Y / B / A |
| 1 / 2 / 8 / 9 | L / ZL / R / ZR |
| 6 / 7 | Minus / Plus |
| `[` / `]` | Capture / Home |
| E | L + R |
| P | Connect a MIDI device |
| Q or Ctrl+C | Quit |

Starting the script changes the adapter address for the session and restarts BlueZ, temporarily dropping other Bluetooth connections. On normal exit (including `Ctrl+C` and `SIGTERM`), the script restores the address and power state it read at startup. After a forced kill (`SIGKILL`), do a full reboot of the Pi and check the address with `bluetoothctl show`. [NUXBT Switch 2 pairing notes](https://github.com/hannahbee91/nuxbt/blob/main/docs/Switch-2.md)

### Upstream sources

- [NUXBT](https://github.com/hannahbee91/nuxbt) provides the virtual controller, live input API, and terminal key mapping.

- [Bleak](https://github.com/hbldh/bleak) provides BLE scanning, connections, and notifications.

- [Blessed](https://github.com/jquast/blessed) draws the TUI and reads terminal keys.

- [dbus-python](https://dbus.freedesktop.org/doc/dbus-python/) reads and updates BlueZ state.

- The fingering table by **jiaqhuan** was adapted into MIDI note numbers and NUXBT button and stick values. The source chart is licensed under CC BY 4.0. [Original fingering table](https://github.com/jiaqhuan/zelda-ocarina-switch2/blob/main/docs/technical-analysis.md#4-the-full-fingering-chart) · [Source credits](https://github.com/jiaqhuan/zelda-ocarina-switch2#sources-and-credits)

## 简体中文

用 BLE MIDI 键盘演奏 Nintendo Switch 2 版《塞尔达传说：时之笛》里的陶笛

### 运行环境

- 已在 HackberryPi CM5 上测试，使用 Raspberry Pi OS / Debian 13 ARM64、系统 Python 3.13.5、BlueZ 5.82 和 NUXBT 3.3.8。

- 需要支持 `AF_BLUETOOTH` 的系统 **Python 3.13+**、已安装 `uv`，以及 NUXBT 所需的 Linux 编译依赖（用于构建 `dbus-python`、`pygobject` 等源码包）。

- 脚本目前使用 `hci0`，通过 Broadcom HCI 命令临时换址。需要 `sudo`、`systemctl`、BlueZ 工具 `hciconfig` 和 `hcitool`，以及已启用的 NUXBT BlueZ override。 [NUXBT 安装与蓝牙配置说明](https://github.com/hannahbee91/nuxbt#bluetooth-permissions)


### 启动和演奏

```sh
uv sync --locked --python /usr/bin/python3 --no-python-downloads
sudo .venv/bin/nuxbt toggle
sudo .venv/bin/python main.py
```

1. 在 Switch 2 打开「手柄 → 更改握法／顺序」，等待 Pro Controller 连接
2. 在终端按 **P** 扫描广播 BLE MIDI 服务的设备。用 **↑ / ↓** 选择，按 **Enter** 连接。按 **S** 重扫，按 **Esc** 返回。
3. 打开游戏，开始你的表演


| 终端按键 | 手柄操作 |
| --- | --- |
| WASD | 左摇杆 |
| 方向键 | 右摇杆 |
| G / V / N / B | 十字键上 / 左 / 右 / 下 |
| I / J / K / L | X / Y / B / A |
| 1 / 2 / 8 / 9 | L / ZL / R / ZR |
| 6 / 7 | 减号 / 加号 |
| `[` / `]` | 截图 / Home |
| E | L + R |
| P | 连接 MIDI 设备 |
| Q 或 Ctrl+C | 退出 |

启动时会临时换址并重启 BlueZ，同一适配器上的其他蓝牙连接会暂时断开。正常退出（含 `Ctrl+C` 和 `SIGTERM`）时会恢复启动前的地址和电源状态。如果程序被强制终止（如 `SIGKILL`），请完整重启 Pi 后用 `bluetoothctl show` 确认地址。 [NUXBT 的 Switch 2 配对说明](https://github.com/hannahbee91/nuxbt/blob/main/docs/Switch-2.md)

### 上游来源

- [NUXBT](https://github.com/hannahbee91/nuxbt) 提供虚拟手柄、实时输入接口和终端键位映射

- [Bleak](https://github.com/hbldh/bleak) 用于 BLE 扫描、连接和接收通知

- [Blessed](https://github.com/jquast/blessed) 用于绘制终端界面和读取按键
  
- [dbus-python](https://dbus.freedesktop.org/doc/dbus-python/) 用于读取和更新 BlueZ 状态
  
- 陶笛指法表来自 **jiaqhuan**，本项目将其转换成 MIDI 音符编号和 NUXBT 按键、摇杆值。原表采用 CC BY 4.0。 [原始指法表](https://github.com/jiaqhuan/zelda-ocarina-switch2/blob/main/docs/technical-analysis.md#4-the-full-fingering-chart) · [原项目署名](https://github.com/jiaqhuan/zelda-ocarina-switch2#sources-and-credits)
