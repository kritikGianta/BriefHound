import importlib


def test_package_imports():
    module = importlib.import_module("briefhound")
    assert module.__version__


def test_core_dependencies_import():
    for name in (
        "langgraph.graph",
        "langgraph.checkpoint.sqlite",
        "langgraph.store.sqlite",
        "langchain_core.tools",
        "langchain_google_genai",
        "langchain_groq",
    ):
        importlib.import_module(name)
