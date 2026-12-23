"""One organization's disposable desktop permissions. No platform grants."""
from threading import RLock
from unicodedata import category, normalize

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)


class Role(Change):
    model_config = ConfigDict(revalidate_instances="always")
    name: str = Field(min_length=1, max_length=48)
    schedule: bool
    names: bool
    slots: bool
    corrections: bool
    refunds: bool
    discount: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def consistent(self):
        visible = "".join(c for c in self.name if category(c) != "Cf")
        self.name = normalize("NFC", " ".join(visible.split()))
        if any(category(c) in {"Cc", "Cs"} for c in self.name):
            raise ValueError("Invalid character in role name")
        if not self.name or (not self.schedule and (self.names or self.slots)):
            raise ValueError("Check role name and schedule access")
        return self


class Assignment(Change):
    role: int | None = Field(ge=1)
    discount: int | None = Field(default=None, ge=0, le=100)


class Team:
    def __init__(self):
        self.lock = RLock()
        self.revision = 0
        self.roles = {}
        self.members = {1: "Анна", 2: "Олег"}
        self.assignments = {1: (1, None), 2: (2, None)}
        for name, names, slots, limit in [
            ("Администратор", True, True, 10), ("Наблюдатель", False, False, 0)
        ]:
            self.save(Role(name=name, revision=self.revision, schedule=True, names=names,
                           slots=slots, corrections=False, refunds=False, discount=limit))

    def check_version(self, change):
        if change.revision != self.revision:
            raise HTTPException(409, "Настройки изменились. Загрузите их заново.")

    def save(self, role, key=None):
        with self.lock:
            if key is not None and type(key) is not int:
                raise HTTPException(422)
            # Validate an independent copy even if the caller changed the input.
            role = Role.model_validate(role)
            self.check_version(role)
            if key is not None and key not in self.roles:
                raise HTTPException(404)
            reserved = {"суперадминистратор", "super admin", "владелец", "основной владелец"}
            if role.name.casefold() in reserved or any(
                other.name.casefold() == role.name.casefold()
                for i, other in self.roles.items() if i != key
            ):
                raise HTTPException(409, "Название занято или зарезервировано")
            key = key or len(self.roles) + 1
            self.roles[key] = role
            # A later increase must not resurrect an old personal cap.
            for member, (assigned, cap) in self.assignments.items():
                if assigned == key and cap is not None and cap > role.discount:
                    self.assignments[member] = key, role.discount
            self.revision += 1
            return self.snapshot()

    def assign(self, member, change):
        with self.lock:
            if type(member) is not int:
                raise HTTPException(422)
            self.check_version(change)
            if member not in self.members:
                raise HTTPException(404)
            if change.role is not None and change.role not in self.roles:
                raise HTTPException(422)
            if change.discount is not None and (change.role is None or
                                                change.discount > self.roles[change.role].discount):
                raise HTTPException(422, "Личный лимит выше лимита должности")
            cap = change.discount
            if change.role is not None and "discount" not in change.model_fields_set:
                previous = self.assignments[member][1]
                if previous is not None:
                    cap = min(previous, self.roles[change.role].discount)
            self.assignments[member] = change.role, cap
            self.revision += 1
            return self.snapshot()

    def permissions(self, member):
        with self.lock:
            if type(member) is not int:
                raise HTTPException(403)
            if member == 0:
                return dict(owner=True, name="Владелец", schedule=True, names=True,
                            slots=True, corrections=True, refunds=True, discount=100)
            role_id, limit = self.assignments.get(member, (None, None))
            if role_id not in self.roles:
                raise HTTPException(403)
            rights = self.roles[role_id].model_dump(exclude={"revision"})
            if limit is not None:
                rights["discount"] = min(limit, rights["discount"])
            return dict(owner=False, **rights)

    def snapshot(self):
        with self.lock:
            return dict(revision=self.revision,
                        roles=[dict(id=i, **r.model_dump(exclude={"revision"}))
                               for i, r in self.roles.items()],
                        members=[dict(id=i, name=name, role=self.assignments[i][0],
                                      discount=self.assignments[i][1])
                                 for i, name in self.members.items()])
