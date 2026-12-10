# categorical.proportional_odds_or_adjusted: implementation of toolkits/categorical/proportional_odds_or_adjusted.yaml.
# Common cumulative odds ratio from a proportional-odds model (po_core in categorical_helpers.R).

register_tool("categorical.proportional_odds_or_adjusted", run_po, calls = "ordinal::clm",
              script = function(ctx) cat_script("po_core", "%||%", relevel = "exposure")(ctx))
