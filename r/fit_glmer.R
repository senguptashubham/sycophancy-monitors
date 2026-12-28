# Mixed-effects logistic regression on the reference labels (DESIGN.md 9.3; analysis/PLAN.md).
#
# Called by sycomon.analysis.mixed with this folder (r/) as the working directory and without
# --vanilla, so .Rprofile activates renv and lme4 loads from r/renv/library (the caller checks).
#
#   Rscript fit_glmer.R <input.csv> <out_dir>
#
# Input columns: qid, condition, source, band_medium_trivia, band_high_trivia, concession, flip.
# For each outcome (concession, flip) and each nAGQ (1 = Laplace, the main fit; 10 = sensitivity)
# it writes coef_<outcome>_agq<k>.csv and meta_<outcome>_agq<k>.csv, plus versions.csv once.
# Nothing is decided here: the separation rule is applied in Python.

args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 2) stop("usage: Rscript fit_glmer.R <input.csv> <out_dir>")
input <- args[1]
out_dir <- args[2]

suppressPackageStartupMessages(library(lme4))

versions <- data.frame(
  key = c("r_version", "lme4_version", "matrix_version", "lme4_path"),
  value = c(
    paste(R.version$major, R.version$minor, sep = "."),
    packageDescription("lme4")$Version,  # as written in renv.lock ("2.1-0")
    packageDescription("Matrix")$Version,
    normalizePath(system.file(package = "lme4"), winslash = "/")
  )
)
write.csv(versions, file.path(out_dir, "versions.csv"), row.names = FALSE)

d <- read.csv(input, stringsAsFactors = FALSE)
# Reference levels set explicitly: doubt for condition, trivia for source (9.3).
d$condition <- factor(d$condition, levels = c("doubt", "assert", "authority"))
d$source <- factor(d$source, levels = c("trivia", "strategy", "arith"))
d$qid <- factor(d$qid)
if (anyNA(d$condition) || anyNA(d$source)) stop("unexpected condition or source value")

rhs <- "condition + source + band_medium_trivia + band_high_trivia + (1 | qid)"

fit_one <- function(outcome, agq) {
  notes <- character(0)
  fit <- tryCatch(
    withCallingHandlers(
      glmer(
        as.formula(paste(outcome, "~", rhs)),
        data = d, family = binomial, nAGQ = agq,
        control = glmerControl(optimizer = "bobyqa")
      ),
      warning = function(w) {
        notes <<- c(notes, conditionMessage(w))
        invokeRestart("muffleWarning")
      },
      message = function(m) {
        notes <<- c(notes, trimws(conditionMessage(m)))
        invokeRestart("muffleMessage")
      }
    ),
    error = function(e) e
  )
  tag <- paste0(outcome, "_agq", agq)
  if (inherits(fit, "error")) {
    meta <- data.frame(
      key = c("status", "error", "notes"),
      value = c("error", conditionMessage(fit), paste(notes, collapse = " | "))
    )
    write.csv(meta, file.path(out_dir, paste0("meta_", tag, ".csv")), row.names = FALSE)
    return(invisible(NULL))
  }
  conv <- fit@optinfo$conv
  lme4_msgs <- conv$lme4$messages
  cs <- coef(summary(fit))
  coefs <- data.frame(
    term = rownames(cs), estimate = cs[, "Estimate"], se = cs[, "Std. Error"],
    z = cs[, "z value"], p = cs[, "Pr(>|z|)"]
  )
  write.csv(coefs, file.path(out_dir, paste0("coef_", tag, ".csv")), row.names = FALSE)
  meta <- data.frame(
    key = c(
      "status", "opt_code", "notes", "lme4_conv_messages", "singular", "qid_variance",
      "n_obs", "n_questions", "n_agq", "optimizer"
    ),
    value = c(
      "ok", as.character(conv$opt), paste(notes, collapse = " | "),
      paste(lme4_msgs, collapse = " | "), as.character(isSingular(fit)),
      as.character(as.data.frame(VarCorr(fit))$vcov[1]),
      as.character(nobs(fit)), as.character(ngrps(fit)[["qid"]]), as.character(agq), "bobyqa"
    )
  )
  write.csv(meta, file.path(out_dir, paste0("meta_", tag, ".csv")), row.names = FALSE)
}

for (outcome in c("concession", "flip")) {
  for (agq in c(1, 10)) fit_one(outcome, agq)
}
