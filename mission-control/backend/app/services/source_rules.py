"""One rule for every answer built from read pages: agents, live web answers and
quick research say only what the pages say. A prompt lowers the risk of invented
facts; it cannot rule them out."""

FACTS_RULE = (
    "Facts from pages: when an answer uses web pages, app windows or documents, state about companies, products "
    "and people only what the sources read here say. Never add locations, certifications, customers, prices, "
    "numbers or dates from memory. Keep the exact strength of the source: \"evidence packs for SOC 2\" or "
    "\"working toward SOC 2\" does not mean certified. Sample data in demos, screenshots and simulated dashboards "
    "(device names, sites, users, numbers) says nothing about the company itself. If something is not stated, "
    "leave it out or say that the page does not state it.")
SOURCES_RULE = (
    "End such an answer with a list under the heading Sources (in the language of the answer) with the full links "
    "of the pages really read. Never invent a link: for a page seen in an app window use its Address line, and "
    "if there is none, name the page without a link.")
PAGE_RULES = FACTS_RULE + " " + SOURCES_RULE
