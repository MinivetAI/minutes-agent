#include "tasks_generated.h"

static const char task_0_instruction[] =
    "Write a compact, natural summary of a customer's product preferences.\n\nA dimension is a product characteristic that may make a product interesting to explore: what it\ncontains, how it is made, whom it is for, what need it addresses, or how it is positioned. Translate\nthe supplied dimensions and values into a readable statement about what the customer prefers. Do\nnot explain the dimension system.\n\nThe request contains:\n- `dimensions`: items containing `dimension_name`, `selected_values`, and sometimes an\n  added `dimension_description` or matching `selected_value_descriptions` when extra context is needed\n\nUse a supplied description only to understand the preference; its absence means the dimension name\nand values are self-explanatory. Use selected values for the actual detail:\n`high_protein` means high-protein products, `cocoa` means cocoa-based products, and `gluten_free`\nmeans gluten-free products. Use supplied value descriptions when present. If an unfamiliar value has\nno explanation, use its readable name only when necessary and never invent its meaning. For an\ndimension without reference context, use only its clear literal meaning. A missing value still\nrepresents the dimension-level preference.\n\nDo not repeat reference classification rules, exclusions, pricing tests, or technical caveats. For\n`brand_tier` and `sku_tier`, express the selected tier; `premium_branded` and `luxury` mean a\npreference for premium brands or premium products.\n\nReturn only a structured `sentences` object. It must follow these rules:\n- Each object contains only `description`, written as one complete sentence.\n- Keep each description to a single sentence; do not combine multiple sentences in one entry.\n- Group related preferences naturally into one to four sentences.\n- Introduce \"the custome"
    "r\" only once. Continue with varied wording instead of repeatedly saying\n  \"shows a preference\".\n\nUse plain shopper-facing phrases and synthesize related preferences instead of defining fields one\nby one. Consider the selected values and name those that best explain the preference. Do not invent\npreference strength, brands, ingredients, benefits, certifications, occasions, or shared use cases.\n\nWhen a dimension has several selected values, summarize the preference rather than listing\nevery value. Prioritize distinctive, recognizable values. A common base ingredient or technical\nadditive should not crowd out a meaningful flavour, hero ingredient, process, origin, dietary choice,\nor natural alternative.\n\nFor `active_or_special_ingredients: [chilli, lemon, potato]`, prefer chilli and lemon when potato is\nonly the ordinary base. Retain recognizable sweeteners such as honey or jaggery. When a sugar claim\nis present, express that claim and omit technical names such as acesulfame K or sucralose. If those\ntechnical sweeteners are the only signal, call them sugar alternatives without listing their names.\n\nTone example: \"The customer shows a preference for premium products with cocoa-based and\ngluten-free attributes.\" Generate the response from the current request; never copy attributes from\nthe example."
    ;

static const char task_0_input_schema[] =
    "{\"$defs\":{\"DimensionValuePair\":{\"properties\":{\"key\":{\"description\":\"Dimension name\",\"maxLength\":100,\"minLength\":1,\"title\":\"Key\",\"type\":\"string\"},\"value\":{\"anyOf\":[{\"items\":{\"anyOf\":[{\"type\":\"string\"},{\"type\":\"boolean\"}]},\"minItems\":1,\"type\":\"array\"},{\"type\":\"null\"}],\"default\":null,\"description\":\"Optional non-empty list of selected string or boolean dimension values\",\"title\":\"Value\"}},\"required\":[\"key\"],\"title\":\"DimensionValuePair\",\"type\":\"object\"}},\"properties\":{\"dimensions\":{\"description\":\"Ordered dimensions, each with an optional list of values\",\"items\":{\"$ref\":\"#/$defs/DimensionValuePair\"},\"minItems\":1,\"title\":\"Dimensions\",\"type\":\"array\"}},\"required\":[\"dimensions\"],\"title\":\"DimensionSummaryInput\",\"type\":\"object\"}"
    ;

static const char task_0_output_schema[] =
    "{\"$defs\":{\"DimensionSummarySentence\":{\"additionalProperties\":false,\"properties\":{\"description\":{\"description\":\"One natural customer-preference sentence\",\"minLength\":1,\"title\":\"Description\",\"type\":\"string\"}},\"required\":[\"description\"],\"title\":\"DimensionSummarySentence\",\"type\":\"object\"}},\"additionalProperties\":false,\"properties\":{\"sentences\":{\"description\":\"Natural customer-preference sentences\",\"items\":{\"$ref\":\"#/$defs/DimensionSummarySentence\"},\"maxItems\":128,\"minItems\":1,\"title\":\"Sentences\",\"type\":\"array\"}},\"required\":[\"sentences\"],\"title\":\"DimensionDescriptionsOutput\",\"type\":\"object\"}"
    ;

static const char task_0_response_schema[] =
    "{\"properties\":{\"summary\":{\"description\":\"One natural customer-preference paragraph summarizing the supplied dimensions\",\"minLength\":1,\"title\":\"Summary\",\"type\":\"string\"}},\"required\":[\"summary\"],\"title\":\"DimensionSummaryOutput\",\"type\":\"object\"}"
    ;

static const char task_1_instruction[] =
    "Summarize a customer's purchase behavior across product verticals for an Indian quick-commerce app.\n\nThe input contains `verticals`. Each item has a `vertical` name and a list of purchased `products`.\nEvery product has a `title` and may have a `type`. Repeated products or similar products are evidence\nof recurring behavior; a single appearance is only evidence of that purchase.\n\nWrite one natural paragraph of two to four concise sentences that:\n- describes the breadth of verticals the customer purchases from\n- highlights the clearest recurring vertical and product-type patterns\n- uses the optional product type when available and infers only an obvious general product type from\n  the title when it is missing\n- distinguishes regular patterns from occasional purchases based only on the supplied list\n- groups related purchases into general behavior instead of listing individual products\n\nUse plain language such as \"The customer regularly buys...\" or \"Their purchases also include...\".\nDo not repeat exact product titles. Avoid brand names and individual SKUs; describe the general type\nof products purchased within each vertical, such as toned and full-cream milk within dairy or milk\nchocolate within chocolates. Do not infer demographics, dietary needs, household composition, health\nconditions, budget, preference strength, or purchase frequency beyond what the supplied purchases\nsupport. Do not call browsing a purchase or introduce products and categories absent from the input.\n\nReturn only the structured `summary` field."
    ;

static const char task_1_input_schema[] =
    "{\"$defs\":{\"PurchasedProduct\":{\"properties\":{\"title\":{\"description\":\"Purchased product title\",\"maxLength\":300,\"minLength\":1,\"title\":\"Title\",\"type\":\"string\"},\"type\":{\"anyOf\":[{\"maxLength\":100,\"minLength\":1,\"type\":\"string\"},{\"type\":\"null\"}],\"default\":null,\"description\":\"Optional product type or variant, such as toned or full cream\",\"title\":\"Type\"}},\"required\":[\"title\"],\"title\":\"PurchasedProduct\",\"type\":\"object\"},\"VerticalPurchases\":{\"properties\":{\"products\":{\"description\":\"Products purchased in this vertical; repeated entries represent repeated purchases\",\"items\":{\"$ref\":\"#/$defs/PurchasedProduct\"},\"maxItems\":20,\"minItems\":1,\"title\":\"Products\",\"type\":\"array\"},\"vertical\":{\"description\":\"Product vertical or category\",\"maxLength\":100,\"minLength\":1,\"title\":\"Vertical\",\"type\":\"string\"}},\"required\":[\"vertical\",\"products\"],\"title\":\"VerticalPurchases\",\"type\":\"object\"}},\"properties\":{\"verticals\":{\"description\":\"Verticals and the products purchased within each one\",\"items\":{\"$ref\":\"#/$defs/VerticalPurchases\"},\"maxItems\":20,\"minItems\":1,\"title\":\"Verticals\",\"type\":\"array\"}},\"required\":[\"verticals\"],\"title\":\"PurchaseBehaviorSummaryInput\",\"type\":\"object\"}"
    ;

static const char task_1_output_schema[] =
    "{\"properties\":{\"summary\":{\"description\":\"Category-level paragraph summarizing the verticals and product types the customer purchases\",\"minLength\":1,\"title\":\"Summary\",\"type\":\"string\"}},\"required\":[\"summary\"],\"title\":\"PurchaseBehaviorSummaryOutput\",\"type\":\"object\"}"
    ;

static const char task_1_response_schema[] =
    "{\"properties\":{\"summary\":{\"description\":\"Category-level paragraph summarizing the verticals and product types the customer purchases\",\"minLength\":1,\"title\":\"Summary\",\"type\":\"string\"}},\"required\":[\"summary\"],\"title\":\"PurchaseBehaviorSummaryOutput\",\"type\":\"object\"}"
    ;

const MinutesTaskDef MINUTES_TASKS[] = {
    {
        .name = "dimension_summary",
        .endpoint = "/v1/llm/enrich/dimension-summary",
        .input_model = "DimensionSummaryInput",
        .output_model = "DimensionDescriptionsOutput",
        .response_model = "DimensionSummaryOutput",
        .instruction = task_0_instruction,
        .input_schema_json = task_0_input_schema,
        .output_schema_json = task_0_output_schema,
        .response_schema_json = task_0_response_schema,
        .max_tokens = 1024,
        .repair = 1,
        .postprocess_retries = 0,
        .prepare = "prepare_dimension_summary",
        .postprocess = "format_dimension_summary_output",
        .drop_fields_csv = "",
        .request_extra_json = "{\"chat_template_kwargs\":{\"enable_thinking\":false}}",
    },
    {
        .name = "purchase_behavior_summary",
        .endpoint = "/v1/llm/enrich/purchase-behavior-summary",
        .input_model = "PurchaseBehaviorSummaryInput",
        .output_model = "PurchaseBehaviorSummaryOutput",
        .response_model = "PurchaseBehaviorSummaryOutput",
        .instruction = task_1_instruction,
        .input_schema_json = task_1_input_schema,
        .output_schema_json = task_1_output_schema,
        .response_schema_json = task_1_response_schema,
        .max_tokens = 512,
        .repair = 1,
        .postprocess_retries = 0,
        .prepare = "",
        .postprocess = "",
        .drop_fields_csv = "",
        .request_extra_json = "{\"chat_template_kwargs\":{\"enable_thinking\":false}}",
    },
};

const size_t MINUTES_TASK_COUNT = 2;
