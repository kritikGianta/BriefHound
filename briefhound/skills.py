"""Skill name normalisation and counting.

The LLM extracts skills per posting; this module merges spelling variants deterministically
("Postgres" -> "PostgreSQL") and counts each skill once per posting. It also provides a keyword
fallback used when every LLM is unavailable, so a run never ends without skills.
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping

from briefhound.schemas import Posting, SkillCount

_CANONICAL: dict[str, list[str]] = {
    "SQL": ["sql", "structured query language", "sql queries", "t-sql", "tsql", "pl/sql", "plsql"],
    "PostgreSQL": ["postgres", "postgresql", "postgre sql", "psql", "postgre"],
    "MySQL": ["mysql", "my sql"],
    "Microsoft SQL Server": ["sql server", "mssql", "ms sql", "microsoft sql server"],
    "MongoDB": ["mongo", "mongodb", "mongo db"],
    "Python": ["python", "python3", "python 3", "py"],
    "R": ["r", "r programming", "r language"],
    "Java": ["java", "core java", "java 8", "java 11", "java 17"],
    "JavaScript": ["javascript", "js", "java script", "ecmascript", "es6"],
    "TypeScript": ["typescript", "ts"],
    "React": ["react", "react.js", "reactjs", "react js"],
    "Angular": ["angular", "angularjs", "angular.js"],
    "Vue.js": ["vue", "vue.js", "vuejs"],
    "Node.js": ["node", "node.js", "nodejs", "node js"],
    "Go": ["go", "golang"],
    "C#": ["c#", "csharp", "c sharp"],
    "C++": ["c++", "cpp", "c/c++"],
    ".NET": [".net", "dotnet", "asp.net", ".net core"],
    "Excel": ["excel", "ms excel", "microsoft excel", "advanced excel", "excel vba"],
    "Power BI": ["power bi", "powerbi", "microsoft power bi", "power-bi"],
    "Tableau": ["tableau", "tableau desktop"],
    "Looker": ["looker", "looker studio", "google data studio"],
    "DAX": ["dax"],
    "AWS": ["aws", "amazon web services"],
    "Azure": ["azure", "microsoft azure"],
    "Google Cloud": ["gcp", "google cloud", "google cloud platform"],
    "Docker": ["docker", "containers", "containerization"],
    "Kubernetes": ["kubernetes", "k8s"],
    "CI/CD": ["ci/cd", "cicd", "ci cd", "continuous integration", "continuous delivery"],
    "Git": ["git", "github", "gitlab", "version control"],
    "Linux": ["linux", "unix"],
    "Apache Spark": ["spark", "apache spark", "pyspark"],
    "Apache Airflow": ["airflow", "apache airflow"],
    "Apache Kafka": ["kafka", "apache kafka"],
    "Hadoop": ["hadoop", "hdfs"],
    "Snowflake": ["snowflake"],
    "Databricks": ["databricks"],
    "dbt": ["dbt", "data build tool"],
    "ETL": ["etl", "elt", "etl pipelines", "data pipelines"],
    "Data Warehousing": ["data warehousing", "data warehouse", "dwh"],
    "Data Modeling": ["data modeling", "data modelling"],
    "Data Visualization": ["data visualization", "data visualisation", "dashboards", "dashboarding"],
    "Statistics": ["statistics", "statistical analysis", "statistical modeling"],
    "Machine Learning": ["machine learning", "ml"],
    "Deep Learning": ["deep learning", "dl"],
    "NLP": ["nlp", "natural language processing"],
    "Generative AI": ["generative ai", "genai", "gen ai", "llm", "llms", "large language models"],
    "pandas": ["pandas"],
    "NumPy": ["numpy"],
    "scikit-learn": ["scikit-learn", "sklearn", "scikit learn"],
    "TensorFlow": ["tensorflow"],
    "PyTorch": ["pytorch", "torch"],
    "REST APIs": ["rest", "rest api", "rest apis", "restful", "restful apis", "apis"],
    "Microservices": ["microservices", "micro services", "microservice architecture"],
    "Agile": ["agile", "scrum", "kanban", "agile methodologies"],
    "AutoCAD": ["autocad", "auto cad"],
    "SolidWorks": ["solidworks", "solid works"],
    "MATLAB": ["matlab"],
    "SAP": ["sap"],
    "Salesforce": ["salesforce", "sfdc"],
    "Jira": ["jira"],
    "Communication": ["communication", "communication skills", "verbal communication",
                      "written communication"],
    "Stakeholder Management": ["stakeholder management", "stakeholder engagement"],
    "Problem Solving": ["problem solving", "problem-solving", "analytical thinking"],
    "Project Management": ["project management", "pmp"],
}  # fmt: skip

ALIASES: dict[str, str] = {
    alias: canonical for canonical, aliases in _CANONICAL.items() for alias in aliases
}
for _canonical in _CANONICAL:
    ALIASES.setdefault(_canonical.casefold(), _canonical)

_GENERIC = {
    "experience", "skills", "team", "teamwork", "work", "knowledge", "ability", "degree",
    "bachelor", "masters", "english", "good", "strong", "excellent", "self-motivated",
    "detail oriented", "attention to detail", "fast learner", "hardworking", "passion",
}  # fmt: skip
_MAX_WORDS = 5
# Short or ambiguous aliases are not used for keyword fallback ('r', 'go', 'ts', 'apis'...).
_KEYWORD_EXCLUDE = {"r", "go", "ts", "py", "rest", "apis", "dl", "ml", "torch", "containers",
                    "version control", "dashboards", "node", "spark"}  # fmt: skip


def _key(skill: str) -> str:
    return " ".join(skill.casefold().replace("_", " ").split()).strip(" .,;:-")


def canonical_skill(skill: str) -> str | None:
    key = _key(skill)
    if not key or key in _GENERIC or len(key) > 40 or len(key.split()) > _MAX_WORDS:
        return None
    if key in ALIASES:
        return ALIASES[key]
    # "Strong SQL skills" -> "SQL"; "Experience with Postgres" -> "PostgreSQL".
    stripped = re.sub(
        r"^(strong|advanced|good|basic|proficient in|experience with|knowledge of)\s+", "", key
    )
    stripped = re.sub(r"\s+(skills?|experience|knowledge)$", "", stripped)
    if stripped in ALIASES:
        return ALIASES[stripped]
    if stripped in _GENERIC or not stripped:
        return None
    # Unknown skill: keep the model's spelling but tidy its case.
    original = " ".join(skill.split()).strip(" .,;:-")
    return original if any(c.isupper() for c in original) else original.title()


def normalise_skills(skills: Iterable[str]) -> list[str]:
    seen: dict[str, str] = {}
    for skill in skills:
        canonical = canonical_skill(skill)
        if canonical and canonical.casefold() not in seen:
            seen[canonical.casefold()] = canonical
    return list(seen.values())


def count_skills(
    skills_by_posting: Mapping[str, list[str]], top_n: int = 30
) -> tuple[list[SkillCount], int]:
    """Count each skill at most once per posting and rank by number of postings.

    Shares are relative to postings that mention at least one skill: job APIs return short,
    often boilerplate snippets, so dividing by every posting would understate demand.
    Returns (ranked skills, number of postings that mention skills).
    """
    counts: Counter[str] = Counter()
    display: dict[str, str] = {}
    with_skills = 0
    for skills in skills_by_posting.values():
        unique = {s.casefold(): s for s in skills}
        if unique:
            with_skills += 1
        for key, skill in unique.items():
            counts[key] += 1
            display.setdefault(key, skill)
    denominator = max(with_skills, 1)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], display[kv[0]].casefold()))
    skills = [
        SkillCount(skill=display[key], postings=n, share=round(n / denominator, 3))
        for key, n in ranked[:top_n]
    ]
    return skills, with_skills


_KEYWORD_PATTERNS = [
    (re.compile(rf"(?<![\w+#.]){re.escape(alias)}(?![\w+#])", re.IGNORECASE), canonical)
    for alias, canonical in sorted(ALIASES.items(), key=lambda kv: -len(kv[0]))
    if alias not in _KEYWORD_EXCLUDE and len(alias) > 1
]


def keyword_skills(posting: Posting) -> list[str]:
    """Match known skill names in the title and description. Used alongside the LLM to raise
    recall, and alone when no LLM is available."""
    text = f"{posting.title} {posting.description}"
    found: dict[str, None] = {}
    for pattern, canonical in _KEYWORD_PATTERNS:
        if canonical not in found and pattern.search(text):
            found[canonical] = None
    return list(found)
