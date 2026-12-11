"""The skill taxonomy for US IT staffing, kept as Python data, and fast whole-word skill matching.

Text is first passed through normalize_symbols() ("C#" -> "csharp", ".NET" -> "dotnet", "Java Script" ->
"javascript"), then split into lowercase words. An alias matches only as whole words, so "java" never matches
inside "javascript"."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .textutil import loose


@dataclass(frozen=True)
class Skill:
    family: str              # stable id, e.g. "java", "dotnet", "salesforce"
    label: str               # display name, e.g. "Java"
    aliases: tuple[str, ...]  # lowercased surface forms after normalize_symbols()
    needs_context: bool      # True for ambiguous names (go, r, c ...)
    context: tuple[str, ...]  # words, one of which must appear within 60 chars for needs_context skills


def _s(family: str, label: str, *aliases: str, context: tuple[str, ...] = ()) -> Skill:
    return Skill(family, label, tuple(aliases), bool(context), context)


TAXONOMY: tuple[Skill, ...] = (
    # Languages and platforms
    _s("java", "Java", "java", "j2ee", "jee", "java ee", "core java", "spring boot", "springboot", "hibernate", "jsp",
       "servlets", "struts", "jvm", "java8", "java 8", "java 11", "java 17"),
    _s("spring", "Spring", "spring", "spring mvc", "spring framework", "spring cloud", "spring batch", "spring security",
       context=("boot", "mvc", "java", "framework", "hibernate", "microservices", "cloud", "batch", "security",
                "developer", "j2ee", "rest")),
    _s("javascript", "JavaScript", "javascript", "js", "ecmascript", "es6", "jquery"),
    _s("typescript", "TypeScript", "typescript"),
    _s("nodejs", "Node.js", "nodejs", "node js", "expressjs", "express js", "nestjs"),
    _s("react", "React", "react", "reactjs", "react js", "redux", "nextjs",
       context=("reactjs", "react js", "redux", "nextjs", "developer", "engineer", "javascript", "typescript", "jsx",
                "frontend", "front end", "ui", "hooks", "component", "components", "native", "nodejs", "angular",
                "html", "css", "web", "full stack", "fullstack")),
    _s("react_native", "React Native", "react native"),
    _s("angular", "Angular", "angular", "angularjs", "angular js"),
    _s("vue", "Vue.js", "vue", "vuejs", "vue js", "nuxtjs"),
    _s("frontend", "Front end", "front end", "frontend", "ui developer", "front end developer", "frontend developer"),
    _s("fullstack", "Full stack", "full stack", "fullstack"),
    _s("html_css", "HTML/CSS", "html", "html5", "css", "css3", "sass", "bootstrap"),
    _s("python", "Python", "python", "django", "flask", "fastapi"),
    _s("dotnet", ".NET", "dotnet", "asp dotnet", "vb dotnet", "ado dotnet", "dotnet core", "csharp", "c sharp",
       "entity framework", "wpf", "wcf", "blazor"),
    _s("cplusplus", "C++", "cplusplus", "c plus plus"),
    _s("c", "C", "c", context=("embedded", "programming", "language", "firmware", "unix", "linux", "kernel",
                               "cplusplus", "ansi", "rtos", "microcontroller")),
    _s("go", "Go", "golang", "go", context=("golang", "programming", "language", "goroutine", "goroutines",
                                            "go developer", "go engineer", "go lang", "gin", "grpc")),
    _s("r", "R", "r", context=("rstudio", "r studio", "shiny", "ggplot", "ggplot2", "tidyverse", "cran",
                                    "statistical", "r programming", "r developer", "r language", "r shiny")),
    _s("rust", "Rust", "rust", context=("programming", "developer", "cargo", "language", "systems", "tokio",
                                        "rust developer", "engineer")),
    _s("swift", "Swift", "swift", "swiftui", context=("ios", "xcode", "swiftui", "iphone", "apple", "cocoa",
                                                       "objective", "mobile", "ipad")),
    _s("objective_c", "Objective-C", "objective c", "objc"),
    _s("kotlin", "Kotlin", "kotlin"),
    _s("scala", "Scala", "scala", "akka"),
    _s("ruby", "Ruby", "ruby", "ruby on rails", "ror",
       context=("rails", "programming", "developer", "ruby on rails", "ror", "engineer", "language", "gem")),
    _s("php", "PHP", "php", "laravel", "symfony", "codeigniter"),
    _s("perl", "Perl", "perl"),
    _s("powershell", "PowerShell", "powershell"),
    _s("shell", "Shell scripting", "shell scripting", "bash scripting", "unix scripting", "ksh"),
    _s("julia", "Julia", "julia", context=("programming", "language", "julia developer", "scientific computing")),
    _s("dart", "Dart", "dart", context=("flutter", "programming", "language", "mobile", "developer")),
    _s("flutter", "Flutter", "flutter"),
    _s("ios", "iOS", "ios", "ios developer", "xcode"),
    _s("android", "Android", "android", "android developer"),
    _s("vba", "VBA", "vba", "excel vba", "excel macros"),
    _s("microservices", "Microservices", "microservices", "micro services"),
    _s("graphql", "GraphQL", "graphql"),
    _s("embedded", "Embedded", "embedded systems", "embedded software", "firmware", "rtos"),
    # Databases
    _s("sql", "SQL", "sql"),
    _s("sql_server", "SQL Server", "sql server", "mssql", "ms sql", "tsql", "t sql", "ssis", "ssrs", "ssas"),
    _s("oracle", "Oracle", "oracle", "plsql", "pl sql", "oracle dba", "oracle database"),
    _s("postgresql", "PostgreSQL", "postgresql", "postgres"),
    _s("mysql", "MySQL", "mysql"),
    _s("mongodb", "MongoDB", "mongodb", "mongo"),
    _s("nosql", "NoSQL", "nosql", "cassandra", "dynamodb", "couchbase", "cosmos db", "cosmosdb"),
    _s("db2", "DB2", "db2"),
    _s("teradata", "Teradata", "teradata"),
    _s("dba", "Database administration", "dba", "database administrator", "database administration"),
    _s("elasticsearch", "Elasticsearch", "elasticsearch", "elastic search", "elk stack", "kibana", "opensearch"),
    # Cloud and DevOps
    _s("aws", "AWS", "aws", "amazon web services", "ec2", "cloudformation", "aws lambda", "eks"),
    _s("azure", "Azure", "azure", "microsoft azure", "azure data factory", "adf", "aks"),
    _s("gcp", "GCP", "gcp", "google cloud", "google cloud platform"),
    _s("devops", "DevOps", "devops", "ci cd", "cicd", "jenkins", "ansible", "puppet", "azure devops", "gitlab ci",
       "github actions"),
    _s("kubernetes", "Kubernetes", "kubernetes", "k8s", "openshift"),
    _s("docker", "Docker", "docker", "containerization"),
    _s("terraform", "Terraform", "terraform"),
    _s("sre", "SRE", "sre", "site reliability", "site reliability engineer", "site reliability engineering"),
    _s("linux", "Linux/Unix", "linux", "unix", "red hat", "rhel", "solaris", "aix", "centos", "ubuntu"),
    _s("sysadmin", "System administration", "system administrator", "systems administrator", "sysadmin",
       "windows server", "active directory", "exchange server", "office 365 administrator"),
    _s("vmware", "VMware", "vmware", "vsphere", "esxi", "vcenter"),
    _s("network", "Networking", "network engineer", "network administrator", "ccna", "ccnp", "ccie", "cisco",
       "juniper", "routing and switching", "firewall"),
    _s("security", "Cybersecurity", "cybersecurity", "cyber security", "information security", "infosec", "siem",
       "penetration testing", "cissp", "soc analyst", "iam", "okta", "sailpoint", "cyberark"),
    _s("splunk", "Splunk", "splunk"),
    _s("helpdesk", "Help desk", "help desk", "helpdesk", "desktop support", "service desk"),
    # Data and analytics
    _s("spark", "Spark", "spark", "apache spark", "pyspark", "spark sql",
       context=("apache", "pyspark", "hadoop", "scala", "data", "databricks", "streaming", "sql", "big data",
                "python", "developer", "engineer", "etl")),
    _s("hadoop", "Hadoop", "hadoop", "hive", "hdfs", "mapreduce", "sqoop", "big data", "cloudera"),
    _s("kafka", "Kafka", "kafka", "confluent"),
    _s("snowflake", "Snowflake", "snowflake"),
    _s("databricks", "Databricks", "databricks"),
    _s("airflow", "Airflow", "airflow", "apache airflow"),
    _s("informatica", "Informatica", "informatica", "powercenter", "power center", "iics", "idq"),
    _s("etl", "ETL", "etl", "data warehouse", "data warehousing", "datastage", "ab initio", "abinitio", "talend",
       "data engineer", "data engineering"),
    _s("tableau", "Tableau", "tableau"),
    _s("power_bi", "Power BI", "power bi", "powerbi", "dax"),
    _s("bi", "Business intelligence", "business intelligence", "cognos", "microstrategy", "obiee", "qlik",
       "qlikview", "qlik sense", "looker", "business objects"),
    _s("data_science", "Data science", "data science", "data scientist", "data scientists"),
    _s("machine_learning", "Machine learning", "machine learning", "deep learning", "tensorflow", "pytorch",
       "scikit learn", "computer vision", "nlp", "natural language processing", "llm", "generative ai", "genai",
       "ml engineer", "artificial intelligence", "mlops"),
    _s("data_analyst", "Data analyst", "data analyst", "data analysis", "data analytics"),
    _s("sas", "SAS", "sas", "base sas", "sas programmer", "sas programming"),
    # ERP, CRM and business platforms
    _s("sap_abap", "SAP ABAP", "abap", "sap abap"),
    _s("sap", "SAP", "sap", "abap", "sap hana", "s4hana", "s 4hana", "sap fico", "sap mm", "sap sd", "sap basis",
       "sap bw", "sap hcm", "successfactors", "ariba", "sap pp", "sap wm", "sap ewm", "fiori"),
    _s("salesforce", "Salesforce", "salesforce", "sfdc", "salesforce apex", "visualforce", "lightning web components", "lwc",
       "sales cloud", "service cloud", "vlocity", "salesforce cpq", "marketing cloud"),
    _s("dynamics", "Microsoft Dynamics", "dynamics 365", "d365", "dynamics crm", "dynamics ax", "dynamics nav",
       "dynamics gp", "microsoft dynamics"),
    _s("workday", "Workday", "workday", "workday hcm",
       context=("hcm", "consultant", "integration", "integrations", "studio", "financials", "payroll",
                "implementation", "analyst", "developer", "eib", "workday hcm", "reporting")),
    _s("servicenow", "ServiceNow", "servicenow", "service now"),
    _s("peoplesoft", "PeopleSoft", "peoplesoft", "peoplecode"),
    _s("oracle_ebs", "Oracle EBS", "oracle ebs", "oracle apps", "oracle applications", "oracle financials",
       "oracle fusion", "oracle erp", "oracle hcm", "oracle scm", "oracle cloud erp"),
    _s("netsuite", "NetSuite", "netsuite"),
    _s("sharepoint", "SharePoint", "sharepoint", "spfx"),
    _s("power_platform", "Power Platform", "power apps", "powerapps", "power automate", "power platform"),
    _s("mulesoft", "MuleSoft", "mulesoft", "mule esb", "anypoint"),
    _s("tibco", "TIBCO", "tibco"),
    _s("boomi", "Boomi", "boomi"),
    _s("rpa", "RPA", "rpa", "uipath", "automation anywhere", "blue prism"),
    _s("aem", "Adobe AEM", "aem", "adobe experience manager"),
    _s("sitecore", "Sitecore", "sitecore"),
    _s("epic", "Epic", "epic", "epic certified",
       context=("emr", "ehr", "certified", "hl7", "healthcare", "epic certified", "epic clarity", "epic cadence",
                "epic beaker", "epic resolute", "epic willow", "epic ambulatory", "epic inpatient", "epic analyst")),
    _s("hl7", "HL7", "hl7", "fhir"),
    _s("cerner", "Cerner", "cerner"),
    _s("crystal_reports", "Crystal Reports", "crystal reports"),
    _s("ada", "Ada", "ada", context=("programming", "language", "ada developer", "spark ada", "avionics")),
    _s("blockchain", "Blockchain", "blockchain", "solidity", "ethereum"),
    # QA
    _s("qa", "QA", "qa", "quality assurance", "qa tester", "qa analyst", "qa engineer", "manual testing",
       "software testing", "test engineer", "test lead"),
    _s("test_automation", "Test automation", "selenium", "test automation", "automation testing", "sdet",
       "cucumber", "testng", "cypress", "appium", "automation tester"),
    _s("performance_testing", "Performance testing", "performance testing", "loadrunner", "jmeter", "neoload",
       "performance tester"),
    # Project and business roles
    _s("project_manager", "Project manager", "project manager", "project management", "pmp", "program manager",
       "pmo"),
    _s("scrum_master", "Scrum master", "scrum master", "scrum", "agile coach", "safe agilist", "csm"),
    _s("business_analyst", "Business analyst", "business analyst", "business analysis", "business systems analyst"),
    _s("product_owner", "Product owner", "product owner"),
    _s("ux", "UX/UI design", "ux designer", "ui ux", "ux ui", "user experience", "figma", "ui designer"),
    _s("technical_writer", "Technical writer", "technical writer", "technical writing"),
)

# Families whose names are written with symbols ("C#", "C++", ".NET", "Node.js"). The plain full-text index
# stores "C#" as the word "c", so these are found only through the index's item_skills table.
_SYMBOL_FAMILIES = frozenset({"dotnet", "cplusplus", "nodejs"})
# Extra phrases for fts_query() that exist only before normalize_symbols() joins them.
_FTS_EXTRA = {"javascript": ("java script",), "sap": ("s 4hana",)}
# Narrower families that are written in a broader one: a Node.js or TypeScript job is a JavaScript job, so a
# question about JavaScript also takes them. One way only: a Node.js question does not take plain JavaScript,
# and nothing here ever makes JavaScript count as Java.
_INCLUDES: dict[str, tuple[str, ...]] = {"javascript": ("typescript", "nodejs")}

_BY_FAMILY: dict[str, Skill] = {s.family: s for s in TAXONOMY}


def expand(families) -> list[str]:
    """The families plus the narrower families each one includes ("javascript" -> also "typescript", "nodejs"),
    in order, without repeats."""
    out: list[str] = []
    for f in families or ():
        for x in (f, *_INCLUDES.get(f, ())):
            if x not in out:
                out.append(x)
    return out

# ---------------------------------------------------------------------------------------------------------
# normalize_symbols

_SYMBOL_SUBS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?<![a-z0-9])c\s?#(?![a-z0-9#])"), " csharp "),
    (re.compile(r"(?<![a-z0-9])c\s?\+\+"), " cplusplus "),
    (re.compile(r"(?<![a-z0-9.])(asp|vb|ado)\.net(?![a-z0-9])"), r" \1 dotnet "),
    (re.compile(r"(?<![a-z0-9.])\.net(?![a-z0-9])"), " dotnet "),
    (re.compile(r"(?<![a-z0-9])dot\s?net(?![a-z0-9])"), " dotnet "),
    (re.compile(r"(?<![a-z0-9])node\s?\.?\s?js(?![a-z0-9])"), " nodejs "),
    (re.compile(r"(?<![a-z0-9.])([a-z]+)\.js(?![a-z0-9])"), r" \1js "),
    (re.compile(r"(?<![a-z0-9])java[\s-]+script(?![a-z0-9])"), " javascript "),
    (re.compile(r"(?<![a-z0-9])s\s?/\s?4\s?hana(?![a-z0-9])"), " s4hana "),
]
_SPACED = re.compile(r"(?<![a-z0-9])[a-z](?: [a-z]){3,11}(?![a-z0-9])")
_WORD = re.compile(r"[^\W_]+")


def _single_word_aliases() -> frozenset[str]:
    return frozenset(a for s in TAXONOMY for a in s.aliases if " " not in a)


_SINGLE = _single_word_aliases()


def normalize_symbols(text: str) -> str:
    """Lowercased text with skill symbols written as words: "C#" -> " csharp ", "C++" -> " cplusplus ",
    ".NET"/"dotnet" -> " dotnet ", "Node.js" -> " nodejs ", "Vue.js" -> " vuejs ", "Java Script" ->
    " javascript ", and letter-spaced "J A V A" -> "java"."""
    if not text:
        return ""
    t = text.lower()
    if "#" in t or "+" in t or "." in t or "dot" in t or "script" in t or "/" in t:
        for pat, repl in _SYMBOL_SUBS:
            t = pat.sub(repl, t)
    if " " in t:
        t = _SPACED.sub(lambda m: _join_spaced(m.group(0)), t)
    return t


def _join_spaced(s: str) -> str:
    joined = s.replace(" ", "")
    return joined if joined in _SINGLE else s


# ---------------------------------------------------------------------------------------------------------
# Matching

@dataclass(frozen=True, slots=True)
class _Alias:
    family: str
    alias: str
    words: tuple[str, ...]


def _build_index() -> dict[str, list[_Alias]]:
    index: dict[str, list[_Alias]] = {}
    for skill in TAXONOMY:
        for alias in skill.aliases:
            words = tuple(_WORD.findall(normalize_symbols(alias)))
            if words:
                index.setdefault(words[0], []).append(_Alias(skill.family, alias, words))
    for entries in index.values():
        entries.sort(key=lambda a: -len(a.words))     # longest phrase first
    return index


_FIRST = _build_index()
_FIRST_SET = frozenset(_FIRST)
_CONTEXT: dict[str, tuple[tuple[str, ...], ...]] = {
    s.family: tuple(tuple(_WORD.findall(normalize_symbols(c))) for c in s.context) for s in TAXONOMY if s.needs_context
}
_WINDOW = 60


def _tokens(text: str) -> tuple[list[str], list[int], list[int]]:
    words: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for m in _WORD.finditer(normalize_symbols(text)):
        words.append(m.group(0))
        starts.append(m.start())
        ends.append(m.end())
    return words, starts, ends


def _has_context(family: str, words: list[str], starts: list[int], ends: list[int], i: int, j: int) -> bool:
    lo, hi = starts[i] - _WINDOW, ends[j - 1] + _WINDOW
    a = i
    while a > 0 and starts[a - 1] >= lo:
        a -= 1
    b = j
    while b < len(words) and ends[b] <= hi:
        b += 1
    window = words[a:b]
    for phrase in _CONTEXT[family]:
        n = len(phrase)
        for k in range(len(window) - n + 1):
            if tuple(window[k:k + n]) == phrase:
                return True
    return False


def scan_detail(text: str) -> dict[str, tuple[int, str]]:
    """family -> (hits, first alias found), whole-word matches on normalize_symbols(text)."""
    if not text:
        return {}
    words, starts, ends = _tokens(text)
    if not _FIRST_SET.intersection(words):
        return {}
    found: dict[str, tuple[int, str]] = {}
    covered: dict[str, int] = {}      # family -> end of its last match ("core java" is one hit, not two)
    for i, w in enumerate(words):
        entries = _FIRST.get(w)
        if not entries:
            continue
        for entry in entries:
            if covered.get(entry.family, -1) > i:
                continue
            n = len(entry.words)
            if n > 1 and tuple(words[i:i + n]) != entry.words:
                continue
            if entry.family in _CONTEXT and not _has_context(entry.family, words, starts, ends, i, i + n):
                continue
            covered[entry.family] = i + n
            hits, first = found.get(entry.family, (0, entry.alias))
            found[entry.family] = (hits + 1, first)
    return found


def scan(text: str) -> dict[str, int]:
    """family -> number of whole-word hits in the text. Ambiguous skills (Go, R, C ...) count only with one of
    their context words within 60 characters."""
    return {f: h for f, (h, _first) in scan_detail(text).items()}


_ROLE_WORDS = re.compile(r"\s+(?:developers?|engineers?|consultants?|programmers?|devs?|roles?|positions?|"
                         r"placements?|resumes?|skills?|jobs?|candidates?|experts?|specialists?|architects?|"
                         r"leads?|admins?|administrators?)$")
_SENIORITY = re.compile(r"^(?:sr|senior|jr|junior|lead|principal|staff|mid|entry level)\s+")


def _key(term: str) -> str:
    return " ".join(_WORD.findall(normalize_symbols(term)))


def _build_lookup() -> dict[str, Skill]:
    lookup: dict[str, Skill] = {}
    for skill in TAXONOMY:
        for name in (skill.family, skill.family.replace("_", " "), skill.label, *skill.aliases):
            k = _key(name)
            if k and k not in lookup:
                lookup[k] = skill
    return lookup


_LOOKUP = _build_lookup()


def resolve(term: str) -> Skill | None:
    """The skill a user's words name ("Java", "C#", ".net", "Spring Boot", "sql_server", "Python developers"),
    or None."""
    if not term:
        return None
    k = _key(term)
    if not k:
        return None
    skill = _LOOKUP.get(k)
    if skill is None:
        stripped = _SENIORITY.sub("", _ROLE_WORDS.sub("", k))
        if stripped and stripped != k:
            skill = _LOOKUP.get(stripped)
    return skill


# Software products outside the taxonomy that share their maker's name. They are never indexed (they stay plain
# words, searched as typed); askplan uses them only to read "Guidewire placements" as a skill, not a client.
PRODUCT_NAMES = frozenset({
    "guidewire", "policycenter", "claimcenter", "billingcenter", "duck creek", "pega", "pegasystems", "appian",
    "outsystems", "mendix", "murex", "calypso", "temenos", "veeva", "kronos", "onbase",
})


def is_technology(term: str) -> bool:
    """True when the words name a skill: one in the taxonomy ("Salesforce", "Workday consultants") or a listed
    product that shares its maker's name ("Guidewire", "Pega developers")."""
    if resolve(term) is not None:
        return True
    k = _key(term or "")
    return bool(k) and (k in PRODUCT_NAMES or _SENIORITY.sub("", _ROLE_WORDS.sub("", k)) in PRODUCT_NAMES)


def get(family: str) -> Skill | None:
    """The skill with this family id."""
    return _BY_FAMILY.get(family)


def has_symbol(family: str) -> bool:
    """True for C#/.NET, C++ and Node.js, which the plain full-text index cannot find."""
    return family in _SYMBOL_FAMILIES


def fts_query(family: str) -> str | None:
    """An FTS5 MATCH expression of the family's alias phrases (quoted, no prefix '*'), or None for families
    written with symbols."""
    skill = _BY_FAMILY.get(family)
    if skill is None or has_symbol(family):
        return None
    phrases: list[str] = []
    for alias in (*skill.aliases, *_FTS_EXTRA.get(family, ())):
        words = " ".join(_WORD.findall(alias))
        if words and words not in phrases:
            phrases.append(words)
    return " OR ".join(f'"{p}"' for p in phrases) or None


# Terms whose prefix search finds a different skill: "java*" also finds "javascript". Only java is listed
# (spec 4.1.9): "spring*" finding "springboot" is wanted, and one-letter terms never get a "*".
_PREFIX_CLASH = frozenset({"java"})


def prefix_clash(term: str) -> bool:
    """True when a search for term* would also find another skill ("java*" finds "javascript")."""
    return _key(term) in _PREFIX_CLASH


def matches(value: str, families: list[str], words: list[str]) -> bool:
    """True when the value names one of the families or a narrower family they include (as a whole, or as words
    inside it such as "Java/J2EE Developer"), or contains one of the user's own words that are not in the
    taxonomy."""
    if not value:
        return False
    fams = set(expand(families))
    if fams:
        skill = resolve(value)
        if skill is not None and skill.family in fams:
            return True
        if fams.intersection(scan(value)):
            return True
    lv = loose(value)
    return any(lw and lw in lv for lw in (loose(w) for w in words or ()))


__all__ = ["Skill", "TAXONOMY", "PRODUCT_NAMES", "normalize_symbols", "resolve", "is_technology", "scan",
           "scan_detail", "fts_query", "has_symbol", "matches", "get", "prefix_clash", "expand"]
