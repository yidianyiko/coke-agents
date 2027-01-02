# -*- coding: utf-8 -*-
"""WhatsApp 渠道接线层。

`connector/adapters/whatsapp/` 是**协议层**（Evolution API / Meta Cloud API
的 HTTP 客户端与消息格式转换）；这个包是**接线层**，负责把协议层产出的
StandardMessage 接到 Coke 自己的 inputmessages / outputmessages 管道上，
对照的是 `connector/ecloud/` 里 ecloud_input.py + ecloud_output.py 那一对。
"""
