from __future__ import annotations

from stackemic import GET, POST, BaseModel, Session


class User(BaseModel):
    __tablename__ = "users"

    # Field annotations (Stackemic infers types and schema)
    id: int
    name: str

    # Static-style endpoint (no self), uses Session proxy
    @GET("by_name")
    def by_name(self, name):  # type: ignore[no-redef]
        # Query pattern: query → filter → first (single_lookup)
        return Session.query(User).filter(User.name == name).first()


class Version(BaseModel):
    __tablename__ = "versions"

    id: int
    original_id: int
    tag: str

    # Static-style endpoint for creation: add → commit
    @POST("create_version")
    def create_version(self, original_id, tag):  # type: ignore[no-redef]
        v = Version(original_id=original_id, tag=tag)
        Session.add(v)
        Session.commit()
        return v
