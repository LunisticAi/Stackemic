# ruff: noqa: F821

from types import SimpleNamespace

import pytest
from stackemic import POST, BaseModel, Factory, Stack, Stackemic
from stackemic.core.context.endpoint import (
    EndpointContext,
    clear_current_endpoint_context,
    set_current_endpoint_context,
)
from stackemic.core.context.values import Ctx
from stackemic.core.contracts.config import RouteSpec
from stackemic.core.factories import FactoryData, FactoryExpansionError, expand_factory
from stackemic.databases import SQLite


def _team(name: str, slug: str, *agents: str) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        slug=slug,
        agents=[SimpleNamespace(name=agent.title(), slug=agent) for agent in agents],
    )


def _heavy_framework(
    *,
    team_count: int = 8,
    agent_count: int = 6,
    command_count: int = 5,
) -> SimpleNamespace:
    teams = []
    for team_index in range(team_count):
        agents = []
        for agent_index in range(agent_count):
            commands = [
                SimpleNamespace(
                    name=f"Command{command_index}",
                    slug=f"command_{command_index}",
                )
                for command_index in range(command_count)
            ]
            agents.append(
                SimpleNamespace(
                    name=f"Agent{agent_index}",
                    slug=f"agent_{agent_index}",
                    commands=commands,
                )
            )
        teams.append(
            SimpleNamespace(
                name=f"Team{team_index}",
                slug=f"heavy_team_{team_index}",
                agents=agents,
            )
        )
    return SimpleNamespace(teams=teams)


class WorkbenchFactory(Factory):
    tag = "workbench"

    def load(self):
        return SimpleNamespace(
            teams=[
                _team("Research", "factory_research", "planner", "writer"),
                _team("Coding", "factory_coding", "reviewer", "fixer"),
            ]
        )

    for team in data.teams:

        class TeamRun(Stack(BaseModel)):
            __name__ = f"{team.name}Run"
            __tablename__ = f"{team.slug}_runs"

            run_id: str
            status: str

            for agent in team.agents:

                @POST(f"agents/{agent.slug}/run")
                def run_agent(self, **args):
                    return self.ctx.workbench.run_agent(team.slug, agent.slug, args)


def test_factory_expands_multiple_stacks_and_methods():
    stacks = expand_factory(WorkbenchFactory).stacks

    assert [stack.__name__ for stack in stacks] == ["ResearchRun", "CodingRun"]
    assert [stack.__tablename__ for stack in stacks] == [
        "factory_research_runs",
        "factory_coding_runs",
    ]

    research_config = stacks[0].get_config()
    research_routes = {
        route.method_name: route.path
        for route in research_config.routes
        if route.owner == "ResearchRun"
    }
    assert research_routes["run_planner"].endswith("/agents/planner/run")
    assert research_routes["run_writer"].endswith("/agents/writer/run")

    coding_config = stacks[1].get_config()
    coding_routes = {
        route.method_name: route.path
        for route in coding_config.routes
        if route.owner == "CodingRun"
    }
    assert coding_routes["run_reviewer"].endswith("/agents/reviewer/run")
    assert coding_routes["run_fixer"].endswith("/agents/fixer/run")


def test_factory_generated_method_binds_template_variables():
    stacks = expand_factory(WorkbenchFactory).stacks
    calls = []

    class Runtime:
        def run_agent(self, team, agent, args):
            calls.append((team, agent, args))
            return {"team": team, "agent": agent, "args": args}

    context = EndpointContext(
        app=None,
        request=None,
        route_spec=RouteSpec(
            id="",
            owner="ResearchRun",
            path="/agents/planner/run",
            http_method="POST",
            method_name="run_planner",
        ),
        _ctx=Ctx({"workbench": Runtime()}),
    )

    set_current_endpoint_context(context)
    try:
        result = stacks[0].run_planner(topic="memory")
    finally:
        clear_current_endpoint_context()

    assert result == {
        "team": "factory_research",
        "agent": "planner",
        "args": {"topic": "memory"},
    }
    assert calls == [("factory_research", "planner", {"topic": "memory"})]


def test_factory_rejects_duplicate_generated_stack_names():
    class DuplicateFactory(Factory):
        def load(self):
            return SimpleNamespace(
                teams=[
                    _team("Same", "same_one", "planner"),
                    _team("Same", "same_two", "writer"),
                ]
            )

        for team in data.teams:

            class TeamRun(Stack(BaseModel)):
                __name__ = f"{team.name}Run"
                __tablename__ = f"{team.slug}_runs"

                status: str

    with pytest.raises(FactoryExpansionError, match="duplicate stack"):
        expand_factory(DuplicateFactory)


def test_factory_load_can_receive_app_context():
    class ContextFactory(Factory):
        def load(self, ctx):
            return SimpleNamespace(teams=[_team(ctx["name"], ctx["slug"], "planner")])

        for team in data.teams:

            class TeamRun(Stack(BaseModel)):
                __name__ = f"{team.name}Run"
                __tablename__ = f"{team.slug}_runs"

                status: str

    stacks = expand_factory(ContextFactory, ctx={"name": "Contextual", "slug": "contextual"}).stacks

    assert [stack.__name__ for stack in stacks] == ["ContextualRun"]
    assert stacks[0].__tablename__ == "contextual_runs"


def test_factory_expansion_reports_the_loaded_data():
    loaded = SimpleNamespace(teams=[_team("Reported", "reported", "planner")])

    class ReportingFactory(Factory):
        def load(self):
            return loaded

        for team in data.teams:

            class TeamRun(Stack(BaseModel)):
                __name__ = f"{team.name}Run"
                __tablename__ = f"{team.slug}_runs"

                status: str

    assert expand_factory(ReportingFactory).data is loaded


def test_factory_expands_from_supplied_data_without_loading():
    class SuppliedFactory(Factory):
        def load(self):
            raise AssertionError("load() must not be called for supplied data")

        for team in data.teams:

            class TeamRun(Stack(BaseModel)):
                __name__ = f"{team.name}Run"
                __tablename__ = f"{team.slug}_runs"

                status: str

    supplied = SimpleNamespace(teams=[_team("Supplied", "supplied", "planner")])

    expansion = expand_factory(SuppliedFactory, supplied=FactoryData(supplied))

    assert [stack.__name__ for stack in expansion.stacks] == ["SuppliedRun"]
    assert expansion.data is supplied


def test_supplied_data_expands_to_the_same_stacks_as_loading():
    loaded = expand_factory(WorkbenchFactory)
    supplied = expand_factory(WorkbenchFactory, supplied=FactoryData(loaded.data))

    assert [stack.__name__ for stack in supplied.stacks] == [
        stack.__name__ for stack in loaded.stacks
    ]
    assert [route.id for stack in supplied.stacks for route in stack.get_config().routes] == [
        route.id for stack in loaded.stacks for route in stack.get_config().routes
    ]


def test_factory_expands_heavy_nested_stacks_methods_and_runtime_routes():
    class HeavyFactory(Factory):
        tag = "heavy"

        def load(self):
            return _heavy_framework()

        for team in data.teams:

            class TeamRun(Stack(BaseModel)):
                __name__ = f"{team.name}Run"
                __tablename__ = f"{team.slug}_runs"

                run_id: str
                status: str

                for agent in team.agents:
                    for command in agent.commands:

                        @POST(f"agents/{agent.slug}/commands/{command.slug}/run")
                        def run_command(self, **args):
                            return self.ctx.heavy.run(team.slug, agent.slug, command.slug, args)

            class TeamEvent(Stack(BaseModel)):
                __name__ = f"{team.name}Event"
                __tablename__ = f"{team.slug}_events"

                run_id: str
                event_type: str

                for agent in team.agents:

                    @POST(f"agents/{agent.slug}/events")
                    def append_event(self, **args):
                        return self.ctx.heavy.event(team.slug, agent.slug, args)

    stacks = expand_factory(HeavyFactory).stacks

    assert len(stacks) == 16
    assert len({stack.__name__ for stack in stacks}) == 16
    assert len({stack.__tablename__ for stack in stacks}) == 16

    run_stack = next(stack for stack in stacks if stack.__name__ == "Team0Run")
    event_stack = next(stack for stack in stacks if stack.__name__ == "Team0Event")

    run_methods = [name for name in vars(run_stack) if name.startswith("run_command_")]
    event_methods = [name for name in vars(event_stack) if name.startswith("append_event_")]
    assert len(run_methods) == 30
    assert len(event_methods) == 6
    assert "run_command_agent_0_command_0" in run_methods
    assert "run_command_agent_5_command_4" in run_methods

    api = Stackemic(
        "heavy-factory",
        factories=[HeavyFactory],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    generated_routes = [
        route
        for route in api.config.routes
        if route.owner.startswith("Team") and route.owner.endswith(("Run", "Event"))
    ]

    assert len(api._stacks) == 16
    assert len(generated_routes) == 288
    assert any(
        route.owner == "Team7Run"
        and route.method_name == "run_command_agent_5_command_4"
        and route.path.endswith("/agents/agent_5/commands/command_4/run")
        for route in generated_routes
    )


def test_stackemic_rejects_factory_in_stacks_argument():
    with pytest.raises(TypeError, match="factories=\\[\\.\\.\\.\\]"):
        Stackemic(
            "factory-runtime",
            stacks=[WorkbenchFactory],
            database=SQLite(),
        )
