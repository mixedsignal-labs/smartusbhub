# 数据线控制 Demo

`examples/extras/dataline_control.py`

## 功能说明

断开第一通道的 USB2.0 数据线，等待 2 秒后重新连接。全程**保持供电**，
可以观察下游 USB2.0 设备重新枚举。

这是 SmartUSBHub 区别于普通 USB Hub 的招牌能力：数据线可以由软件单独
控制，与电源互不影响。

## 环境要求

- Python 3.7+，已安装 SDK 或在源码目录运行
- 一台支持 USB2.0 数据线切换的 SmartUSBHub，第 1 通道接入 USB2.0 设备

## 运行

```shell
python examples/extras/dataline_control.py
```

## 预期输出

```
Product: HBP_USB2_4CH  Channel under test: 1
disconnect USB2 data lines (power stays on)
USB2 data line status: {1: 0}
reconnect USB2 data lines
USB2 data line status: {1: 1}
```

## 关键 API

| API | 用途 |
| --- | --- |
| `set_channel_usb2_dataline(ch, state=0/1)` | 断开或恢复通道 USB2.0 数据线 |
| `get_channel_usb2_dataline_status(ch)` | 回读 USB2.0 数据线状态 |
| `set_channel_power(ch, state=1)` | 先上电——demo 全程保持供电 |

## 注意事项

- 典型用途：不拔线强制 USB 设备重新枚举、远程恢复卡死的设备、测试台架
  中脚本化地开关设备。
