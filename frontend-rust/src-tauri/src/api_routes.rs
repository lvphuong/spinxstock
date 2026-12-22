//! The sidecar routes the webview may call through the generic `api_request` command.
//!
//! The webview never holds the bearer token, and it may not reach every route either: lifecycle
//! routes (`/v1/shutdown`), run creation, event streams and team sign-in/sign-out (which carry a
//! password and a token) have their own commands, and anything not listed here is refused before
//! a request is made. Path parameters are checked against the
//! shapes the backend accepts (ticker, document hash, report id, task id, portfolio and
//! transaction ids).

use serde::Deserialize;
use serde_json::{Map, Value};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum HttpMethod {
    Get,
    Post,
    Put,
    Delete,
}

impl HttpMethod {
    pub fn as_reqwest(self) -> reqwest::Method {
        match self {
            Self::Get => reqwest::Method::GET,
            Self::Post => reqwest::Method::POST,
            Self::Put => reqwest::Method::PUT,
            Self::Delete => reqwest::Method::DELETE,
        }
    }
}

#[derive(Debug, Clone, Copy)]
enum Seg {
    Lit(&'static str),
    Ticker,
    DocumentId,
    ReportId,
    TaskId,
    PortfolioId,
    TransactionId,
}

use HttpMethod::{Delete, Get, Post, Put};
use Seg::{DocumentId, Lit, PortfolioId, ReportId, TaskId, Ticker, TransactionId};

/// Every route reachable through `api_request` (path segments after the leading `/`).
const ROUTES: &[(HttpMethod, &[Seg])] = &[
    (Get, &[Lit("v1"), Lit("health")]),
    (Get, &[Lit("v1"), Lit("watchlist")]),
    (Put, &[Lit("v1"), Lit("watchlist"), Ticker]),
    (Delete, &[Lit("v1"), Lit("watchlist"), Ticker]),
    (Get, &[Lit("v1"), Lit("documents")]),
    (Post, &[Lit("v1"), Lit("documents")]),
    (Get, &[Lit("v1"), Lit("documents"), DocumentId]),
    (Delete, &[Lit("v1"), Lit("documents"), DocumentId]),
    (
        Post,
        &[Lit("v1"), Lit("documents"), DocumentId, Lit("index")],
    ),
    (Get, &[Lit("v1"), Lit("financials"), Ticker]),
    (Get, &[Lit("v1"), Lit("analytics"), Ticker]),
    (Get, &[Lit("v1"), Lit("market"), Lit("status")]),
    (Get, &[Lit("v1"), Lit("market"), Ticker, Lit("profile")]),
    (Get, &[Lit("v1"), Lit("market"), Ticker, Lit("prices")]),
    (Get, &[Lit("v1"), Lit("market"), Ticker, Lit("foreign")]),
    (Get, &[Lit("v1"), Lit("reports")]),
    (Get, &[Lit("v1"), Lit("reports"), ReportId]),
    (Delete, &[Lit("v1"), Lit("reports"), ReportId]),
    (Get, &[Lit("v1"), Lit("runs"), TaskId]),
    (Get, &[Lit("v1"), Lit("settings")]),
    (Put, &[Lit("v1"), Lit("settings")]),
    (Get, &[Lit("v1"), Lit("team"), Lit("status")]),
    (Put, &[Lit("v1"), Lit("team"), Lit("preferences")]),
    (Post, &[Lit("v1"), Lit("team"), Lit("sync"), Ticker]),
    (
        Post,
        &[Lit("v1"), Lit("team"), Lit("outbox"), Lit("backfill")],
    ),
    (Post, &[Lit("v1"), Lit("team"), Lit("outbox"), Lit("retry")]),
    (Get, &[Lit("v1"), Lit("team"), Lit("reports")]),
    (Get, &[Lit("v1"), Lit("team"), Lit("reports"), ReportId]),
    (
        Get,
        &[
            Lit("v1"),
            Lit("team"),
            Lit("reports"),
            ReportId,
            Lit("share"),
        ],
    ),
    (
        Post,
        &[
            Lit("v1"),
            Lit("team"),
            Lit("reports"),
            ReportId,
            Lit("share"),
        ],
    ),
    (
        Delete,
        &[
            Lit("v1"),
            Lit("team"),
            Lit("reports"),
            ReportId,
            Lit("share"),
        ],
    ),
    (
        Post,
        &[
            Lit("v1"),
            Lit("team"),
            Lit("documents"),
            DocumentId,
            Lit("fetch"),
        ],
    ),
    // the portfolio ledger (ADR 0012); its CSV export is for the Rust side only
    (Get, &[Lit("v1"), Lit("portfolios")]),
    (Post, &[Lit("v1"), Lit("portfolios")]),
    (Get, &[Lit("v1"), Lit("portfolios"), PortfolioId]),
    (Put, &[Lit("v1"), Lit("portfolios"), PortfolioId]),
    (Delete, &[Lit("v1"), Lit("portfolios"), PortfolioId]),
    (
        Get,
        &[
            Lit("v1"),
            Lit("portfolios"),
            PortfolioId,
            Lit("transactions"),
        ],
    ),
    (
        Post,
        &[
            Lit("v1"),
            Lit("portfolios"),
            PortfolioId,
            Lit("transactions"),
        ],
    ),
    (
        Put,
        &[
            Lit("v1"),
            Lit("portfolios"),
            PortfolioId,
            Lit("transactions"),
            TransactionId,
        ],
    ),
    (
        Delete,
        &[
            Lit("v1"),
            Lit("portfolios"),
            PortfolioId,
            Lit("transactions"),
            TransactionId,
        ],
    ),
    // statement import (P2): the body names a file the user picked with pick_statement_file
    (
        Post,
        &[
            Lit("v1"),
            Lit("portfolios"),
            PortfolioId,
            Lit("imports"),
            Lit("preview"),
        ],
    ),
    (
        Post,
        &[Lit("v1"), Lit("portfolios"), PortfolioId, Lit("imports")],
    ),
    // performance and the company screen's position card (P3)
    (
        Get,
        &[
            Lit("v1"),
            Lit("portfolios"),
            PortfolioId,
            Lit("performance"),
        ],
    ),
    (
        Get,
        &[Lit("v1"), Lit("portfolios"), Lit("positions"), Ticker],
    ),
];

const MAX_QUERY_VALUE: usize = 200;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum RouteError {
    #[error("đường dẫn không hợp lệ: {0}")]
    Malformed(String),
    #[error("không được phép gọi {method:?} {path}")]
    NotAllowed { method: HttpMethod, path: String },
    #[error("tham số truy vấn không hợp lệ: {0}")]
    Query(String),
}

fn is_ticker(s: &str) -> bool {
    (3..=10).contains(&s.len())
        && s.bytes()
            .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
}

fn is_lower_hex(s: &str, len: usize) -> bool {
    s.len() == len
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn is_document_id(s: &str) -> bool {
    is_lower_hex(s, 64)
}

pub fn is_task_id(s: &str) -> bool {
    is_lower_hex(s, 32)
}

/// `<prefix>_` followed by 16 lowercase hex digits (report, portfolio and transaction ids).
fn is_prefixed_id(s: &str, prefix: &str) -> bool {
    s.strip_prefix(prefix)
        .and_then(|rest| rest.strip_prefix('_'))
        .is_some_and(|hex| is_lower_hex(hex, 16))
}

fn is_report_id(s: &str) -> bool {
    is_prefixed_id(s, "rpt")
}

pub fn is_portfolio_id(s: &str) -> bool {
    is_prefixed_id(s, "pf")
}

fn matches(seg: Seg, value: &str) -> bool {
    match seg {
        Lit(lit) => lit == value,
        Ticker => is_ticker(value),
        DocumentId => is_document_id(value),
        ReportId => is_report_id(value),
        TaskId => is_task_id(value),
        PortfolioId => is_portfolio_id(value),
        TransactionId => is_prefixed_id(value, "tx"),
    }
}

/// Accept `path` only if it is one of [`ROUTES`] for `method`.
pub fn check_route(method: HttpMethod, path: &str) -> Result<(), RouteError> {
    let rest = path
        .strip_prefix('/')
        .ok_or_else(|| RouteError::Malformed(path.to_owned()))?;
    let segments: Vec<&str> = rest.split('/').collect();
    if segments.iter().any(|s| {
        s.is_empty()
            || !s
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    }) {
        return Err(RouteError::Malformed(path.to_owned()));
    }
    let allowed = ROUTES.iter().any(|(m, pattern)| {
        *m == method
            && pattern.len() == segments.len()
            && pattern
                .iter()
                .zip(&segments)
                .all(|(seg, value)| matches(*seg, value))
    });
    if allowed {
        Ok(())
    } else {
        Err(RouteError::NotAllowed {
            method,
            path: path.to_owned(),
        })
    }
}

/// Turn the webview's query object into string pairs: lower-case keys, scalar values only
/// (`null` is dropped), short strings.
pub fn query_pairs(
    query: Option<&Map<String, Value>>,
) -> Result<Vec<(String, String)>, RouteError> {
    let Some(query) = query else {
        return Ok(Vec::new());
    };
    let mut pairs = Vec::with_capacity(query.len());
    for (key, value) in query {
        if key.is_empty()
            || key.len() > 32
            || !key.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
        {
            return Err(RouteError::Query(key.clone()));
        }
        let text = match value {
            Value::Null => continue,
            Value::Bool(b) => b.to_string(),
            Value::Number(n) => n.to_string(),
            Value::String(s) if s.len() <= MAX_QUERY_VALUE => s.clone(),
            _ => return Err(RouteError::Query(key.clone())),
        };
        pairs.push((key.clone(), text));
    }
    Ok(pairs)
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    const DOC: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    #[test]
    fn listed_routes_pass() {
        assert_eq!(check_route(Get, "/v1/watchlist"), Ok(()));
        assert_eq!(check_route(Put, "/v1/watchlist/HPG"), Ok(()));
        assert_eq!(check_route(Get, &format!("/v1/documents/{DOC}")), Ok(()));
        assert_eq!(
            check_route(Post, &format!("/v1/documents/{DOC}/index")),
            Ok(())
        );
        assert_eq!(check_route(Get, "/v1/market/E1VFVN30/prices"), Ok(()));
        assert_eq!(
            check_route(Delete, "/v1/reports/rpt_0123456789abcdef"),
            Ok(())
        );
        assert_eq!(
            check_route(Get, "/v1/runs/0123456789abcdef0123456789abcdef"),
            Ok(())
        );
        assert_eq!(check_route(Put, "/v1/settings"), Ok(()));
        assert_eq!(check_route(Get, "/v1/team/status"), Ok(()));
        assert_eq!(check_route(Post, "/v1/team/sync/HPG"), Ok(()));
        assert_eq!(
            check_route(Post, &format!("/v1/team/documents/{DOC}/fetch")),
            Ok(())
        );
        assert_eq!(check_route(Get, "/v1/team/reports"), Ok(()));
        assert_eq!(
            check_route(Get, "/v1/team/reports/rpt_0123456789abcdef"),
            Ok(())
        );
        for method in [Get, Post, Delete] {
            assert_eq!(
                check_route(method, "/v1/team/reports/rpt_0123456789abcdef/share"),
                Ok(())
            );
        }
    }

    #[test]
    fn portfolio_routes_check_their_ids() {
        let pf = "/v1/portfolios/pf_0123456789abcdef";
        let tx = format!("{pf}/transactions/tx_fedcba9876543210");
        for method in [Get, Put, Delete] {
            assert_eq!(check_route(method, pf), Ok(()), "{method:?}");
        }
        for method in [Get, Post] {
            assert_eq!(check_route(method, "/v1/portfolios"), Ok(()), "{method:?}");
            let ledger = format!("{pf}/transactions");
            assert_eq!(check_route(method, &ledger), Ok(()), "{method:?}");
        }
        for method in [Put, Delete] {
            assert_eq!(check_route(method, &tx), Ok(()), "{method:?}");
        }
        assert_eq!(check_route(Post, &format!("{pf}/imports/preview")), Ok(()));
        assert_eq!(check_route(Post, &format!("{pf}/imports")), Ok(()));
        assert_eq!(check_route(Get, &format!("{pf}/performance")), Ok(()));
        assert_eq!(check_route(Get, "/v1/portfolios/positions/HPG"), Ok(()));
        for (method, path) in [
            (Post, format!("{pf}/performance")),
            (Get, "/v1/portfolios/positions/hpg".to_owned()),
            (Get, "/v1/portfolios/positions".to_owned()),
            (
                Get,
                "/v1/portfolios/pf_0123456789abcdef/positions/HPG".to_owned(),
            ),
            (Get, format!("{pf}/imports")),
            (Get, format!("{pf}/imports/preview")),
            (
                Post,
                "/v1/portfolios/pf_0123456789abcdeX/imports".to_owned(),
            ),
            (Get, "/v1/portfolios/pf_0123456789ABCDEF".to_owned()),
            (Get, "/v1/portfolios/rpt_0123456789abcdef".to_owned()),
            (Get, "/v1/portfolios/pf_0123456789abcde".to_owned()),
            (Get, "/v1/portfolios/tx_0123456789abcdef".to_owned()),
            (Put, format!("{pf}/transactions/pf_fedcba9876543210")),
            (Get, tx.clone()),
            (Delete, "/v1/portfolios".to_owned()),
            (Get, format!("{pf}/export")),
        ] {
            assert!(
                matches!(
                    check_route(method, &path),
                    Err(RouteError::NotAllowed { .. })
                ),
                "{method:?} {path}"
            );
        }
        // the CSV export (P2) is fetched by the Rust side only
        assert!(check_route(Get, &format!("{pf}/export.csv")).is_err());
    }

    #[test]
    fn team_sign_in_and_out_are_not_for_the_webview() {
        // they carry the password and the device token: only commands::team calls them
        for method in [Get, Post, Put, Delete] {
            for path in ["/v1/team/login", "/v1/team/logout"] {
                assert!(
                    matches!(
                        check_route(method, path),
                        Err(RouteError::NotAllowed { .. })
                    ),
                    "{method:?} {path}"
                );
            }
        }
        assert!(check_route(Post, "/v1/team/sync/hpg").is_err());
        assert!(check_route(Post, "/v1/team/documents/ABC/fetch").is_err());
        assert!(check_route(Put, "/v1/team/reports/rpt_0123456789abcdef/share").is_err());
        assert!(check_route(Delete, "/v1/team/reports/rpt_0123456789abcdef").is_err());
        assert!(check_route(Post, "/v1/team/reports/rpt_XYZ/share").is_err());
    }

    #[test]
    fn other_routes_and_bad_parameters_are_refused() {
        for (method, path) in [
            (Post, "/v1/shutdown"),
            (Post, "/v1/runs"),
            (Get, "/v1/runs/0123456789abcdef0123456789abcdef/events"),
            (Delete, "/v1/watchlist"),
            (Put, "/v1/watchlist/hpg"),
            (Get, "/v1/documents/ABC"),
            (Get, "/v1/reports/rpt_xyz"),
            (Get, "/v1/financials/HPG/extra"),
        ] {
            assert!(
                matches!(
                    check_route(method, path),
                    Err(RouteError::NotAllowed { .. })
                ),
                "{method:?} {path}"
            );
        }
        for path in [
            "v1/health",
            "/v1//health",
            "/v1/../v1/health",
            "/v1/health?x=1",
            "/v1/watchlist/HPG%2F",
            "/v1/health/",
        ] {
            assert!(
                matches!(check_route(Get, path), Err(RouteError::Malformed(_))),
                "{path}"
            );
        }
    }

    #[test]
    fn query_values_are_scalars() {
        let query = json!({"ticker": "HPG", "refresh": true, "dpi": 120, "scope": null});
        let mut pairs = query_pairs(query.as_object()).unwrap();
        pairs.sort();
        assert_eq!(
            pairs,
            vec![
                ("dpi".to_owned(), "120".to_owned()),
                ("refresh".to_owned(), "true".to_owned()),
                ("ticker".to_owned(), "HPG".to_owned()),
            ]
        );
        assert!(query_pairs(json!({"a": [1]}).as_object()).is_err());
        assert!(query_pairs(json!({"Bad-Key": "x"}).as_object()).is_err());
        assert!(query_pairs(json!({"a": "x".repeat(201)}).as_object()).is_err());
        assert_eq!(query_pairs(None).unwrap(), vec![]);
    }
}
