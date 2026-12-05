"""FBR sale-type labels and company-level picker settings."""

from dataclasses import dataclass


THIRD_SCHEDULE_SALE_TYPE = "3rd Schedule Goods"


@dataclass(frozen=True)
class SaleType:
    name: str
    scenario_ids: tuple[str, ...]
    description: str
    default: bool = False
    locked: bool = False


SALE_TYPES = (
    SaleType(
        "Goods at standard rate (default)",
        ("SN001", "SN002", "SN026"),
        "Standard-rated goods supplied in the ordinary course of business.",
        default=True,
        locked=True,
    ),
    SaleType(
        "Steel melting and re-rolling",
        ("SN003",),
        "Steel melting and re-rolling supplies.",
    ),
    SaleType(
        "Ship breaking",
        ("SN004",),
        "Goods recovered from ship-breaking operations.",
    ),
    SaleType(
        "Goods at Reduced Rate",
        ("SN005", "SN028"),
        "Goods taxed at a reduced rate.",
    ),
    SaleType("Exempt goods", ("SN006",), "Goods exempt from sales tax."),
    SaleType(
        "Goods at zero-rate",
        ("SN007",),
        "Goods supplied at a zero tax rate.",
    ),
    SaleType(
        THIRD_SCHEDULE_SALE_TYPE,
        ("SN008", "SN027"),
        "Goods listed in the Third Schedule.",
    ),
    SaleType(
        "Cotton ginners",
        ("SN009",),
        "Cotton supplied by cotton ginners.",
    ),
    SaleType(
        "Telecommunication services",
        ("SN010",),
        "Telecommunication services.",
    ),
    SaleType(
        "Toll Manufacturing",
        ("SN011",),
        "Goods processed under toll manufacturing.",
    ),
    SaleType(
        "Petroleum Products",
        ("SN012",),
        "Petroleum product supplies.",
    ),
    SaleType(
        "Electricity Supply to Retailers",
        ("SN013",),
        "Electricity supplied to retailers.",
    ),
    SaleType("Gas to CNG stations", ("SN014",), "Gas supplied to CNG stations."),
    SaleType("Mobile Phones", ("SN015",), "Mobile phone supplies."),
    SaleType(
        "Processing/Conversion of Goods",
        ("SN016",),
        "Goods processed or converted for a customer.",
    ),
    SaleType(
        "Goods (FED in ST Mode)",
        ("SN017",),
        "Goods subject to FED in sales tax mode.",
    ),
    SaleType(
        "Services (FED in ST Mode)",
        ("SN018",),
        "Services subject to FED in sales tax mode.",
    ),
    SaleType("Services", ("SN019",), "Taxable services."),
    SaleType("Electric Vehicle", ("SN020",), "Electric vehicle supplies."),
    SaleType(
        "Cement /Concrete Block",
        ("SN021",),
        "Cement and concrete block supplies.",
    ),
    SaleType("Potassium Chlorate", ("SN022",), "Potassium chlorate supplies."),
    SaleType("CNG Sales", ("SN023",), "Compressed natural gas sales."),
    SaleType(
        "Goods as per SRO.297(|)/2023",
        ("SN024",),
        "Goods covered by SRO.297(|)/2023.",
    ),
    SaleType("Non-Adjustable Supplies", ("SN025",), "Non-adjustable supplies."),
)

DEFAULT_SALE_TYPE = next(sale_type for sale_type in SALE_TYPES if sale_type.default)
SALE_TYPE_NAMES = tuple(sale_type.name for sale_type in SALE_TYPES)
SALE_TYPE_BY_NAME = {sale_type.name: sale_type for sale_type in SALE_TYPES}


def requires_unit_retail_price(sale_type):
    return sale_type == THIRD_SCHEDULE_SALE_TYPE


# Keep accepting pre-catalog values at machine/import boundaries and when
# editing old invoices. They are intentionally not offered for new manual lines.
LEGACY_SALE_TYPE_CHOICES = (
    ("Goods", "Goods"),
)


def enabled_sale_types(company):
    """Return catalog entries enabled for a company; new entries default on."""
    disabled = set(getattr(company, "disabled_sale_types", []) or [])
    return tuple(
        sale_type
        for sale_type in SALE_TYPES
        if sale_type.locked or sale_type.name not in disabled
    )


def is_sale_type_enabled(company, name):
    """Whether a catalog value is enabled for this company."""
    sale_type = SALE_TYPE_BY_NAME.get(name)
    if sale_type is None or sale_type.locked:
        return True
    return name not in set(getattr(company, "disabled_sale_types", []) or [])
