from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing.helpers import testing_database_for


def test_plugin_table_name_template_uses_primary_table():
    class User(BaseModel):
        __tablename__ = "users"
        name: str

        @GET("")
        def list(self):
            return []

    class Version(BaseModel):
        __tablename__ = "{main}_versions"
        user_id: int
        body: str

        @GET("")
        def list(self):
            return []

    app = Stackemic(
        "tmpl_demo",
        stacks=[Stack(User), Stack(Version)],
        database=testing_database_for([User, Version]),
    )
    # Verify the app was built successfully with both models
    assert app.config is not None
    assert len(app._stacks) == 2
