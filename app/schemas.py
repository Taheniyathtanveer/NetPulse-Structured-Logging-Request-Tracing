from datetime import datetime
from enum import Enum
from ipaddress import IPv4Address

from pydantic import BaseModel, ConfigDict, Field


class DeviceType(str, Enum):
    router = "router"
    switch = "switch"
    server = "server"


class DeviceStatus(str, Enum):
    online = "online"
    offline = "offline"


class DeviceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    type: DeviceType
    ip_address: IPv4Address
    status: DeviceStatus = DeviceStatus.online


class StatusUpdate(BaseModel):
    status: DeviceStatus


class DeviceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    type: DeviceType
    ip_address: IPv4Address
    status: DeviceStatus


class AlertRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    message: str
    created_at: datetime


class DeviceSummary(BaseModel):
    total: int
    online: int
    offline: int


class ProbeResult(BaseModel):
    device_id: int
    status: DeviceStatus
    reachable: bool