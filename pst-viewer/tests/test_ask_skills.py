"""skills (spec 4.1.3): symbol normalisation, Java is never JavaScript, context for ambiguous names,
resolve on user words, FTS queries, `matches` for skills outside the taxonomy."""
import pytest

from pstviewer import skills


def test_taxonomy_size_and_shape():
    assert len(skills.TAXONOMY) >= 80
    families = [s.family for s in skills.TAXONOMY]
    assert len(families) == len(set(families))
    for s in skills.TAXONOMY:
        assert s.aliases and all(a == a.lower() for a in s.aliases), s.family


@pytest.mark.parametrize("text,token", [
    ("C# developer", "csharp"), ("C++ engineer", "cplusplus"), (".NET Core", "dotnet"),
    ("dotnet lead", "dotnet"), ("Node.js backend", "nodejs"), ("Vue.js front end", "vuejs"),
    ("J A V A developer", "java"), ("Java Script", "javascript"), ("java script", "javascript"),
])
def test_normalize_symbols(text, token):
    assert token in skills.normalize_symbols(text).split()


@pytest.mark.parametrize("text,family", [
    ("Senior C# developer", "dotnet"), (".NET Core API", "dotnet"), ("C++ trading systems", "cplusplus"),
    ("Node.js microservices", "nodejs"), ("J A V A developer", "java"), ("Spring Boot and Hibernate", "java"),
])
def test_scan_symbol_and_spaced_skills(text, family):
    assert family in skills.scan(text)


@pytest.mark.parametrize("text", ["JavaScript developer", "Java Script developer", "javascript, TypeScript",
                                  "React and Node.js"])
def test_java_never_matches_javascript(text):
    assert "java" not in skills.scan(text)


def test_java_and_javascript_counted_apart():
    found = skills.scan("Java developer, some JavaScript")
    assert found.get("java") == 1 and found.get("javascript") == 1


def test_go_needs_context():
    assert "go" not in skills.scan("Please go ahead and send the profile.")
    assert "go" not in skills.scan("Good to go for Monday.")
    assert "go" in skills.scan("Golang developer")
    assert "go" in skills.scan("Go developer with Kubernetes")


@pytest.mark.parametrize("word,family", [
    ("Java", "java"), ("java developers", "java"), ("J2EE", "java"), ("Spring Boot", "java"),
    ("C#", "dotnet"), (".NET", "dotnet"), ("Node.js", "nodejs"), ("Salesforce", "salesforce"),
    ("JavaScript", "javascript"),
])
def test_resolve_user_words(word, family):
    s = skills.resolve(word)
    assert s is not None and s.family == family


def test_resolve_unknown_word():
    assert skills.resolve("Guidewire") is None
    assert skills.resolve("") is None


def test_fts_query_quoted_phrases_without_prefix():
    q = skills.fts_query("java")
    assert q and '"java"' in q and "*" not in q
    assert "javascript" not in q.replace('"java script"', "")


@pytest.mark.parametrize("family", ["dotnet", "cplusplus", "nodejs"])
def test_fts_query_none_for_symbol_skills(family):
    assert skills.has_symbol(family)
    assert skills.fts_query(family) is None


def test_matches():
    assert skills.matches("J2EE", ["java"], [])
    assert skills.matches("Java/JEE", ["java"], []) or skills.matches("Java", ["java"], [])
    assert not skills.matches("JavaScript", ["java"], [])
    assert skills.matches("Guidewire PolicyCenter", [], ["Guidewire"])
    assert not skills.matches("Duck Creek", [], ["Guidewire"])


def test_vendor_signature_list_is_a_list_of_families():
    """D13's signature lists several skills: scan sees them, which is why preindex skips signature lines."""
    found = skills.scan("Java | .NET | SAP | Salesforce | QA")
    assert {"java", "dotnet", "salesforce"} <= set(found)


def test_is_technology_reads_products_outside_the_taxonomy():
    """F2: a product named after its maker is a skill when a question is read, yet stays out of the taxonomy."""
    for word in ("Guidewire", "Pega developers", "Duck Creek", "Salesforce", "Workday", "ServiceNow", "Oracle"):
        assert skills.is_technology(word), word
    assert skills.resolve("Guidewire") is None
    for name in ("Northwind Bank", "Contoso Health", "Larkspur Tech", "Oracle Health", ""):
        assert not skills.is_technology(name), name


def test_javascript_includes_nodejs_and_typescript():
    """A Node.js or TypeScript job is a JavaScript job (D02); one way only, and never Java."""
    assert skills.expand(["javascript"]) == ["javascript", "typescript", "nodejs"]
    assert skills.expand(["java"]) == ["java"] and skills.expand([]) == []
    assert skills.matches("Node.js", ["javascript"], [])
    assert skills.matches("Node.js Developer", ["javascript"], [])
    assert skills.matches("TypeScript", ["javascript"], [])
    assert not skills.matches("JavaScript", ["nodejs"], [])
    assert not skills.matches("Node.js", ["java"], [])
    assert not skills.matches("TypeScript", ["java"], [])
