"""Made-up names and business words for tests/privacy_report.py, each placed in the kinds of text the app reads.

The names come from many regions, since a model trained on English news misses some of them. The business words are
things a company writes with a capital letter that are not people. Every second one is held out. No word is taken from
tests/large_set.py, so that set stays an independent check.
"""

NAMES = {
    "India": [
        "Suresh Reddy", "Ananya Iyer", "Ravi Kumar", "Meenakshi Sundaram", "Harpreet Singh", "Deepa Nair",
        "Arjun Banerjee", "Kavya Deshmukh", "Vikram Chauhan", "Lata Kulkarni", "Imran Qureshi", "Nandini Rao",
    ],
    "English": [
        "Emily Carter", "James Whitfield", "Grace Hall", "Mark Baker", "Hannah Price", "Bill Turner",
        "Olivia Stone", "Peter Wood", "Laura Banks", "Simon Field",
    ],
    "Europe": [
        "Katarzyna Nowak", "Jürgen Schäfer", "Søren Lindholm", "Giulia Ferrari", "Ivana Petrović", "Pieter de Vries",
        "Anaïs Lefèvre", "Miklós Szabó", "Oksana Kovalenko", "Eoin Gallagher",
    ],
    "Latin America": [
        "Mateo Fernández", "Camila Rojas", "Thiago Oliveira", "Lucía Herrera", "Joaquín Morales", "Beatriz Almeida",
    ],
    "Africa and Middle East": [
        "Chidi Okonkwo", "Amina Diallo", "Thandiwe Mokoena", "Yusuf al-Masri", "Leila Haddad", "Kwame Boateng",
        "Fatemeh Karimi", "Omar Benali",
    ],
    "East Asia": [
        "Wei Zhang", "Haruto Tanaka", "Nguyen Thi Lan", "Min-jun Park", "Siti Rahmawati", "Xiaoling Chen",
        "Yuki Sato", "Somchai Wongsa",
    ],
}

# kind: (column name in a table, words)
WORDS = {
    "place": ("Site", [
        "Bath", "Leuven", "Nashik", "Turku", "Galway", "Porto", "Lund", "Querétaro", "Basel", "Coimbatore", "Reading",
        "Florence", "Odense", "Vadodara", "Split", "Windsor", "Salem", "Adelaide",
    ]),
    "product": ("Product", [
        "Zelvora 10 mg", "Nuvantia", "Corbexil 250 mg", "Alderin Forte", "Pexalon", "Marvella Gel", "Dorvane 5 ml",
        "Sanctura Plus", "Belvarex", "Tamsin Cream", "Orlista 120 mg", "Kestora",
    ]),
    "project": ("Project", [
        "Aurora", "Magnolia", "Falcon", "Northstar", "Jasmine", "Phoenix", "Heather", "Atlas", "Willow", "Orion",
        "Robin", "Sequoia",
    ]),
    "everyday word": ("Topic", [
        "Breakfast", "Dinner", "Parking", "Recycling", "Laundry", "Carpool", "Snacks", "Furniture", "Lighting",
        "Stationery", "Ventilation", "Badges", "Uniforms", "Newsletter",
    ]),
    "tool": ("System", [
        "Jira", "Confluence", "Grafana", "Jenkins", "Tableau", "Workday", "Kibana", "Salesforce", "Ansible", "Figma",
        "Power Automate", "Docker Compose",
    ]),
    "team or role": ("Department", [
        "Quality Assurance", "Regulatory Affairs", "Plant Engineering", "Treasury", "Night Shift", "Works Council",
        "Site Director", "Lab Services", "Internal Audit", "Facilities", "Head of Logistics", "Change Board",
    ]),
    "process": ("Step", [
        "Cold Rinse", "Batch Release", "Final Inspection", "Line Clearance", "Root Cause", "Kick Off", "Dry Run",
        "Gate Review", "Stock Count", "Goods Receipt", "Visual Check", "Sterile Filling",
    ]),
    "company": ("Supplier", [
        "Maplewood Packaging", "Orbis Freight", "Harlow Instruments", "Vantage Foods", "Delmar Plastics",
        "Pinnacle Tools", "Sterling Labels", "Monarch Glass", "Cobalt Systems", "Hartmann Pumps",
    ]),
    # People in general. A model that looks for "a person" hides these too, and with them who a rule is for.
    "job title": ("Position", [
        "Forklift Driver", "Payroll Clerk", "Scrum Master", "Night Nurse", "Packaging Operator", "Chief Accountant",
        "Sales Representative", "Maintenance Technician", "Truck Driver", "Assistant Controller", "Welder",
        "Lead Chemist",
    ]),
    "group of people": ("Applies to", [
        "Temporary staff", "Night workers", "Pregnant women", "Shareholders", "Newcomers", "Apprentices", "Interns",
        "Trainees", "Seasonal workers", "Retired colleagues", "Parents", "Subcontractors",
    ]),
    "date": ("Month", ["April", "June", "August", "Diwali", "Easter", "Eid", "Christmas", "Monday"]),
}

# How each thing appears in a document. {x} is the name or word, {first} a person's first name.
NAME_TEXTS = {
    "sentence": "Please send the signed form to {x} before Friday.",
    "start of sentence": "{x} approved the request on 12 March and informed the team.",
    "chat": "User U104: ask {x}, they know how the machine works",
    "heading": "Interview with {x}",
    "list": "- {x} (night shift)",
    "signature": "Kind regards,\n{x}",
    "after a title": "The Lead Pharmacist {x} signed the batch record.",
    "among groups": "Interns and trainees report to {x} during the first month.",
    "first name": "User U117: Thanks {first}, that works for me.",
}
NAME_COLUMNS = ["Employee", "Contact", "Approved by", "Remarks"]
WORD_TEXTS = {
    "sentence": "The new rules for {x} start next week.",
    "start of sentence": "{x} is on the agenda until 14:20, see the plan.",
    "chat": "User U104: any news about {x}? I need it today",
    "heading": "{x}",
    "rule": "Requests are entered in the portal. {x} receive 12 days per year. Wrong details delay the request.",
    "labelled": "First came {kind} {x}. The slides will be shared after the meeting.",
}
# Only said of things that people label this way.
PEOPLE = ("job title", "group of people")  # the only kinds that can receive something, as in "rule"
LABELS = {"place": "site", "product": "product", "project": "project", "tool": "system", "company": "supplier"}


def names(held_out: bool) -> list[tuple[str, str]]:
    """(region, name)"""
    return [(region, name) for region, group in NAMES.items() for name in group[held_out::2]]


def words(held_out: bool) -> list[tuple[str, str, str]]:
    """(kind, column name, word)"""
    return [(kind, column, word) for kind, (column, group) in WORDS.items() for word in group[held_out::2]]
