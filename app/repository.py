from __future__ import annotations

from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Alert, Device


class DeviceRepository(Protocol):
    def add(self, device: Device) -> Device: ...
    def get(self, device_id: int) -> Device | None: ...
    def get_by_ip(self, ip_address: str) -> Device | None: ...
    def list(self) -> list[Device]: ...
    def change_status(self, device: Device, new_status: str) -> bool: ...
    def add_alert(self, alert: Alert) -> Alert: ...
    def list_alerts(self) -> list[Alert]: ...


class SQLiteDeviceRepository:
    def __init__(self, session: Session):
        self.session = session

    def add(self, device: Device) -> Device:
        self.session.add(device)
        self.session.flush()
        return device

    def get(self, device_id: int) -> Device | None:
        return self.session.get(Device, device_id)

    def get_by_ip(self, ip_address: str) -> Device | None:
        return self.session.scalar(select(Device).where(Device.ip_address == ip_address))

    def list(self) -> list[Device]:
        return list(self.session.scalars(select(Device).order_by(Device.id)))

    def change_status(self, device: Device, new_status: str) -> bool:
        result = self.session.execute(
            update(Device)
            .where(Device.id == device.id, Device.status != new_status)
            .values(status=new_status),
            execution_options={"synchronize_session": False},
        )
        self.session.refresh(device)
        return result.rowcount == 1

    def add_alert(self, alert: Alert) -> Alert:
        self.session.add(alert)
        self.session.flush()
        return alert

    def list_alerts(self) -> list[Alert]:
        return list(self.session.scalars(select(Alert).order_by(Alert.id)))