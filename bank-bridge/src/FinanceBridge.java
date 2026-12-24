package ai.palaia.finance;

import java.io.*;
import java.net.Authenticator;
import java.net.PasswordAuthentication;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.*;
import java.util.*;
import java.util.function.Function;
import java.util.function.Supplier;
import org.kapott.hbci.GV.HBCIJob;
import org.kapott.hbci.GV_Result.*;
import org.kapott.hbci.callback.AbstractHBCICallback;
import org.kapott.hbci.exceptions.ProcessException;
import org.kapott.hbci.manager.*;
import org.kapott.hbci.passport.*;
import org.kapott.hbci.status.*;
import org.kapott.hbci.structures.*;

/**
 * One bank operation per process. Secrets travel on stdin, never argv or disk. Stdout is a small
 * JSON-lines protocol; all library output is discarded. Only app approval can suspend a request; it
 * resumes on the literal 'continue'.
 */
public final class FinanceBridge {
  static {
    // Bank XML must never resolve local files or external network resources.
    System.setProperty("javax.xml.accessExternalDTD", "");
    System.setProperty("javax.xml.accessExternalSchema", "");
    System.setProperty("javax.xml.accessExternalStylesheet", "");
  }

  static final PrintStream OUTPUT = System.out;
  static final BufferedReader INPUT =
      new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
  static final Set<String> JOBS =
      Set.of("SaldoReq", "KUmsAll", "KUmsAllCamt", "WPDepotList", "WPDepotUms");
  static final Set<String> failures = new HashSet<>();
  // FinTS return-code list 2026-02-03, B.3; see docs/banking.md for the
  // meanings and conservative exclusions (in particular 3010 and 3905).
  static final Set<String> BENIGN_CODES =
      Set.of("3050", "3060", "3076", "3920", "3955", "3956");
  static final Set<String> warningCodes = new TreeSet<>();
  static final Set<String> balanceWarnings = new LinkedHashSet<>();
  // Every warning and error code, for the diagnostic report only.
  static final Set<String> returnCodes = new TreeSet<>();
  static String causeClass;
  static final List<Object> tanMethods = new ArrayList<>();
  static final int MAX_ROWS = 10_000;
  static final int MAX_APPROVAL_WAIT = 600;
  static Map<String, String> request;
  static int approvals;

  static Map<String, Object> obj(Object... pairs) {
    Map<String, Object> out = new LinkedHashMap<>();
    for (int i = 0; i < pairs.length; i += 2) out.put((String) pairs[i], pairs[i + 1]);
    return out;
  }

  static String json(Object x) {
    if (x == null) return "null";
    if (x instanceof Number || x instanceof Boolean) return x.toString();
    if (x instanceof Map<?, ?> m) {
      List<String> a = new ArrayList<>();
      m.forEach((k, v) -> a.add(json(k.toString()) + ":" + json(v)));
      return "{" + String.join(",", a) + "}";
    }
    if (x instanceof Collection<?> c)
      return "[" + String.join(",", c.stream().map(FinanceBridge::json).toList()) + "]";
    String s = x.toString();
    StringBuilder b = new StringBuilder("\"");
    for (char ch : s.toCharArray()) {
      if (ch == '"' || ch == '\\') b.append('\\').append(ch);
      else if (ch < 32) b.append(String.format("\\u%04x", (int) ch));
      else b.append(ch);
    }
    return b.append('"').toString();
  }

  /**
   * Defence in depth for text the bank or a third party writes freely. Never for amounts, IBANs,
   * account numbers or references: a PIN or login can equal some of their digits.
   */
  static String text(String s) {
    if (s == null || request == null) return s;
    for (String key : List.of("pin", "product_id", "user_id", "customer_id")) {
      String secret = request.get(key);
      if (secret != null && !secret.isEmpty()) s = s.replace(secret, "[redacted]");
    }
    return s;
  }

  static List<String> text(List<String> lines) {
    return lines == null ? null : lines.stream().map(FinanceBridge::text).toList();
  }

  static void emit(Object value) {
    OUTPUT.println(json(value));
    OUTPUT.flush();
  }

  static String day(Date d) {
    return d == null
        ? null
        : d.toInstant().atZone(ZoneId.of("Europe/Berlin")).toLocalDate().toString();
  }

  static String stamp(Date d) {
    return d == null ? null : d.toInstant().toString();
  }

  static String val(Value v) {
    return v == null ? null : v.getBigDecimalValue().toPlainString();
  }

  static String val(BigDecimalValue v) {
    return v == null ? null : v.getValue().toPlainString();
  }

  static String curr(Value v) {
    return v == null ? null : v.getCurr();
  }

  static String curr(BigDecimalValue v) {
    return v == null ? null : v.getCurr();
  }

  static String accountId(Konto k) {
    // Opaque within this connection, stable across fetches; no substring of a number.
    // Some banks list accounts by IBAN only; those would otherwise share one ID.
    // A German IBAN contains bank code and account number, so the ID stays the
    // same when the bank names the number in one answer and not in another.
    String blz = k.blz, number = k.number;
    if (blank(number) && k.iban != null && k.iban.matches("DE[0-9]{20}")) {
      blz = k.iban.substring(4, 12);
      number = k.iban.substring(12);
    }
    String key = blz + ":";
    if (!blank(number))
      key += number.strip().replaceFirst("^0+(?=.)", "") + ":"
          + (blank(k.subnumber) || k.subnumber.matches("[0\\s]+") ? "" : k.subnumber.strip());
    else key += blank(k.iban) ? "::" + k.type + ":" + k.name : "::" + k.iban;
    try {
      byte[] d =
          java.security.MessageDigest.getInstance("SHA-256")
              .digest(key.getBytes(StandardCharsets.UTF_8));
      return HexFormat.of().formatHex(d).substring(0, 24);
    } catch (Exception e) {
      throw new IllegalStateException();
    }
  }

  static boolean blank(String s) {
    return s == null || s.isBlank();
  }

  /** Whether a balance answer names this account; it may lack the number or the IBAN. */
  static boolean sameAccount(Konto listed, Konto answered) {
    if (accountId(listed).equals(accountId(answered))) return true;
    return (blank(listed.number) || blank(answered.number))
        && !blank(listed.iban)
        && listed.iban.equals(answered.iban);
  }

  static Map<String, Object> account(Konto k) {
    return obj(
        "account_id",
        accountId(k),
        "iban",
        k.iban,
        "number",
        k.number,
        "type",
        text(k.type),
        "currency",
        k.curr,
        "balance",
        null,
        "balance_currency",
        null,
        "balance_time",
        null);
  }

  static HBCIJob job(HBCIHandler h, String name, Konto k) {
    if (!JOBS.contains(name)) throw new IllegalArgumentException("unsupported");
    if (!h.isSupported(name)) {
      failures.add("not_supported");
      throw new IllegalStateException();
    }
    HBCIJob j = h.newJob(name);
    j.setParam("my", k);
    return j;
  }

  static void returns(HBCIStatus status) {
    if (status == null) return;
    // hbci4java hides connection and parser failures here, not in getCause().
    if (causeClass == null)
      for (Exception e : status.getExceptions()) causeClass = errorClass(e);
    for (HBCIRetVal r : status.getRetVals()) {
      if (r.code != null && r.code.matches("[39][0-9]{3}")) returnCodes.add(r.code);
      String text = r.text == null ? "" : r.text.toLowerCase(Locale.ROOT);
      if (r.isError()
          && (text.contains("produkt") || text.contains("product") || text.contains("registrier")))
        failures.add("registration_rejected");
      if (Set.of("9340", "9930", "9931", "9942").contains(r.code))
        failures.add("authentication_failed");
      // Codes only: bank-supplied texts and parameters can contain secrets.
      if (r.isWarning() && !BENIGN_CODES.contains(r.code) && !followedUp(r)) {
        if (r.code.matches("3[0-9]{3}")) warningCodes.add(r.code);
        else failures.add("bank_warning");
      }
    }
  }

  // 3040 "more data follows" with a continuation point: hbci4java repeats the
  // job itself for all five read jobs (redoAllowed() is true, HBCIJobImpl.redo()
  // and HBCIDialog queue the next page), so the data is complete; the earlier
  // 3040 entries only stay in the collected status. Without a continuation
  // point nothing was fetched, so that 3040 stays a warning.
  static boolean followedUp(HBCIRetVal r) {
    return "3040".equals(r.code)
        && r.params != null
        && r.params.length > 0
        && r.params[0] != null
        && !r.params[0].isBlank();
  }

  static void message(HBCIMsgStatus s) {
    if (s != null) {
      returns(s.globStatus);
      returns(s.segStatus);
    }
  }

  static void exception(Throwable t) {
    Set<Throwable> seen = new HashSet<>();
    while (t != null && seen.add(t)) {
      if (t instanceof ProcessException p) message(p.getMsgStatus());
      t = t.getCause();
    }
  }

  static void executionStatus(HBCIExecStatus status) {
    for (var id : status.getCustomerIds()) {
      var d = status.getDialogStatus(id);
      if (d != null) {
        message(d.initStatus);
        message(d.endStatus);
        if (d.msgStatus != null) for (var m : d.msgStatus) message(m);
        for (var e : d.getExceptions()) exception(e);
      }
      var exceptions = status.getExceptions(id);
      if (exceptions != null) for (var e : exceptions) exception(e);
    }
  }

  static Object result(List<Object> rows) {
    if (rows.size() > MAX_ROWS)
      return obj("status", "too_many_rows", "return_codes", new ArrayList<>(returnCodes));
    return obj(
        "status",
        failures.contains("authentication_failed") ? "authentication_failed" : "ok",
        "rows",
        rows,
        "warnings",
        new ArrayList<>(failures),
        "warning_codes",
        new ArrayList<>(warningCodes),
        "return_codes",
        new ArrayList<>(returnCodes),
        "tan_methods",
        tanMethods,
        "balance_unavailable",
        new ArrayList<>(balanceWarnings));
  }

  static boolean balanceEligible(Konto k) {
    // HIUPD's numeric account type, FinTS 3.0 Formals: 30-39 = securities depot,
    // 60-69 = fund depot at an investment company.
    if (k.acctype != null && k.acctype.matches("[36][0-9]")) return false;
    if (k.type != null && k.type.toLowerCase(Locale.ROOT).contains("depot")) return false;
    return (k.iban != null || k.number != null)
        && (k.allowedGVs == null || k.allowedGVs.isEmpty() || k.allowedGVs.contains("HKSAL"));
  }

  static Object accounts(
      Konto[] accounts,
      boolean balancesSupported,
      Function<Konto, HBCIJob> balanceJob,
      Supplier<HBCIExecStatus> execute) {
    List<Object> rows = new ArrayList<>();
    Map<HBCIJob, Map<String, Object>> balances = new LinkedHashMap<>();
    Map<HBCIJob, Konto> asked = new HashMap<>();
    for (Konto k : accounts) {
      Map<String, Object> row = account(k);
      rows.add(row);
      if (!balancesSupported || !balanceEligible(k)) continue;
      try {
        HBCIJob j = balanceJob.apply(k);
        j.addToQueue();
        balances.put(j, row);
        asked.put(j, k);
      } catch (RuntimeException e) {
        exception(e);
        balanceWarnings.add(accountId(k));
      }
    }
    if (!balances.isEmpty()) {
      try {
        // A message/global failure can come from just one account's SaldoReq.
        // Keep the UPD rows even when execute or an individual result fails.
        executionStatus(execute.get());
      } catch (RuntimeException e) {
        exception(e);
      }
      for (var entry : balances.entrySet()) {
        var r = entry.getKey().getJobResult();
        var row = entry.getValue();
        returns(r.getGlobStatus());
        returns(r.getJobStatus());
        if (r.isOK() && r instanceof GVRSaldoReq x) {
          for (var b : x.getEntries()) {
            if (b.konto == null || !sameAccount(asked.get(entry.getKey()), b.konto)) continue;
            if (b.ready == null || b.ready.value == null) continue;
            row.put("balance", val(b.ready.value));
            row.put("balance_currency", curr(b.ready.value));
            row.put("balance_time", stamp(b.ready.timestamp));
          }
        }
        if (row.get("balance") == null) balanceWarnings.add((String) row.get("account_id"));
      }
    }
    return result(rows);
  }

  static String failure() {
    for (String f :
        List.of(
            "registration_rejected",
            "authentication_failed",
            "approval_unsupported",
            "tan_method_missing",
            "tan_media_missing",
            "not_supported")) if (failures.contains(f)) return f;
    return "bank_error";
  }

  /** The innermost cause: a class name only, since messages can contain secrets. */
  static String errorClass(Throwable t) {
    Set<Throwable> seen = new HashSet<>();
    while (t.getCause() != null && seen.add(t)) t = t.getCause();
    String name = t.getClass().getName();
    return name.substring(name.lastIndexOf('.') + 1);
  }

  static Object failed(Throwable e) {
    exception(e);
    return obj(
        "status",
        failure(),
        "return_codes",
        new ArrayList<>(returnCodes),
        "error_class",
        causeClass == null ? errorClass(e) : causeClass,
        "tan_methods",
        tanMethods);
  }

  /** The bank endpoint's way out when palaia routes the add-on through its gateway. */
  static void route() {
    String host = request.get("proxy_host");
    if (host == null) return;
    System.setProperty("https.proxyHost", host);
    System.setProperty("https.proxyPort", request.get("proxy_port"));
    // Python decided that this endpoint takes the proxy; no JVM default exceptions.
    System.setProperty("http.nonProxyHosts", "");
    String user = request.get("proxy_user");
    if (user == null) return;
    char[] password = request.getOrDefault("proxy_password", "").toCharArray();
    Authenticator.setDefault(
        new Authenticator() {
          @Override
          protected PasswordAuthentication getPasswordAuthentication() {
            // Never answer the bank's server with the gateway's credentials.
            return getRequestorType() == RequestorType.PROXY
                ? new PasswordAuthentication(user, password)
                : null;
          }
        });
  }

  static String productVersion() {
    // HKVVB allows five characters: the release number without a suffix.
    String version = request.getOrDefault("version", "").split("-")[0];
    if (version.length() > 5) version = version.substring(0, version.lastIndexOf('.'));
    return version.isEmpty() || version.length() > 5 ? "0" : version;
  }

  static class Callback extends AbstractHBCICallback {
    public void log(String msg, int level, Date d, StackTraceElement trace) {
      /* Includes HKVVB: never log. */
    }

    public void status(HBCIPassport p, int tag, Object[] data) {
      /* No raw status or messages. */
    }

    public void callback(HBCIPassport p, int reason, String msg, int datatype, StringBuffer ret) {
      String answer = null;
      switch (reason) {
        case NEED_PT_PIN:
          answer = request.get("pin");
          break;
        case NEED_COUNTRY:
          answer = "DE";
          break;
        case NEED_BLZ:
          answer = request.get("blz");
          break;
        case NEED_HOST:
          answer = request.get("url");
          break;
        case NEED_PORT:
          answer = "443";
          break;
        case NEED_FILTER:
          answer = "Base64";
          break;
        case NEED_USERID:
          answer = request.get("user_id");
          break;
        case NEED_CUSTOMERID:
          answer = request.getOrDefault("customer_id", request.get("user_id"));
          break;
        case NEED_PT_SECMECH:
          answer = request.get("tan_method");
          tanMethods.clear();
          for (String option : ret.toString().split("\\|")) {
            String[] parts = option.split(":", 2);
            if (parts[0].matches("[0-9]{3}"))
              tanMethods.add(obj("id", parts[0], "name", parts.length > 1 ? text(parts[1]) : ""));
          }
          if (answer == null
              || Arrays.stream(ret.toString().split("\\|"))
                  .noneMatch(s -> s.startsWith(request.get("tan_method") + ":"))) {
            failures.add("tan_method_missing");
            throw new IllegalStateException();
          }
          break;
        case NEED_PT_TANMEDIA:
          answer = request.get("tan_media");
          if (answer == null || answer.isEmpty()) {
            failures.add("tan_media_missing");
            throw new IllegalStateException();
          }
          break;
        case NEED_PT_DECOUPLED:
        case NEED_PT_DECOUPLED_RETRY:
          if (++approvals > 30) throw new IllegalStateException();
          int wait = 0;
          if (reason == NEED_PT_DECOUPLED_RETRY)
            try {
              wait = Math.max(0, Integer.parseInt(ret.toString()));
            } catch (Exception ignored) {
            }
          // hbci4java sleeps for whatever is left of this time after the answer, so
          // Python must know all of it; a longer one cannot be waited out.
          if (wait > MAX_APPROVAL_WAIT) throw new IllegalStateException();
          emit(obj("status", "approval_needed", "retry_after_seconds", wait));
          try {
            if (!"continue".equals(INPUT.readLine())) throw new IllegalStateException();
          } catch (IOException e) {
            throw new IllegalStateException();
          }
          answer = "";
          break;
        case HAVE_INST_MSG:
        case NEED_CONNECTION:
        case CLOSE_CONNECTION:
        case USERID_CHANGED:
          return;
        case WRONG_PIN:
          failures.add("authentication_failed");
          throw new IllegalStateException();
        case NEED_PT_TAN:
        case NEED_PT_PHOTOTAN:
        case NEED_PT_QRTAN:
          failures.add("approval_unsupported");
          throw new IllegalStateException();
        default:
          throw new IllegalStateException(); // no interactive corrections or insecure fallback
      }
      ret.replace(0, ret.length(), answer == null ? "" : answer);
    }
  }

  static String cacheValue(Object key, Object value) {
    String safe = value.toString();
    // Account data can contain the PIN's digits; altered, the next read would
    // ask for another account.
    if (key.toString()
        .matches("(.*\\.)?(number|subnumber|iban|bic|blz|customerid|userid|sysid)")) return safe;
    for (String name : List.of("pin", "product_id")) {
      String secret = request.get(name);
      if (secret != null && !secret.isEmpty()) safe = safe.replace(secret, "[redacted]");
    }
    return safe;
  }

  /** Stores only bank parameters and system/signature IDs. Never PIN or product. */
  static class Passport extends HBCIPassportPinTan implements AutoCloseable {
    Path cache;

    Passport(Path cache) throws Exception {
      super(null, 0);
      this.cache = cache;
      setCheckCert(true);
      // hbci4java splits this value for every connection and fails on null. The
      // proxy itself, if any, is set for the whole process in route().
      setProxy("");
      setCountry("DE");
      setBLZ(request.get("blz"));
      setHost(request.get("url"));
      setPort(443);
      setFilterType("Base64");
      setUserId(request.get("user_id"));
      setCustomerId(request.getOrDefault("customer_id", request.get("user_id")));
      setHBCIVersion("300");
      setPIN(request.get("pin"));
      setSysId("0");
      setSigId(1L);
      if (request.containsKey("tan_method")) setCurrentTANMethod(request.get("tan_method"));
      if (Files.exists(cache)) {
        Properties all = new Properties();
        try (InputStream in = Files.newInputStream(cache)) {
          all.load(in);
        }
        Properties bpd = new Properties(), upd = new Properties();
        all.forEach(
            (k, v) -> {
              String s = (String) k;
              if (s.startsWith("bpd.")) bpd.setProperty(s.substring(4), (String) v);
              if (s.startsWith("upd.")) upd.setProperty(s.substring(4), (String) v);
            });
        if (!bpd.isEmpty()) setBPD(bpd);
        if (!upd.isEmpty()) setUPD(upd);
        setSysId(all.getProperty("sysid", "0"));
        setSigId(Long.parseLong(all.getProperty("sigid", "1")));
      }
    }

    public void saveChanges() {
      if (cache == null) return;
      try {
        Files.createDirectories(cache.getParent());
        Files.setPosixFilePermissions(
            cache.getParent(), PosixFilePermissions.fromString("rwx------"));
        Properties all = new Properties();
        if (getBPD() != null)
          getBPD().forEach((k, v) -> all.setProperty("bpd." + k, cacheValue(k, v)));
        if (getUPD() != null)
          getUPD().forEach((k, v) -> all.setProperty("upd." + k, cacheValue(k, v)));
        all.setProperty("sysid", getSysId());
        all.setProperty("sigid", getSigId().toString());
        Path temp = Files.createTempFile(cache.getParent(), "cache-", ".tmp");
        Files.setPosixFilePermissions(temp, PosixFilePermissions.fromString("rw-------"));
        try (OutputStream out = Files.newOutputStream(temp)) {
          all.store(out, null);
        }
        Files.move(
            temp, cache, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
      } catch (Exception e) {
        throw new IllegalStateException();
      }
    }
  }

  static List<Object> holdings(GVRWPDepotList result) {
    List<Object> rows = new ArrayList<>();
    for (var e : result.getEntries())
      for (var g : e.getEntries()) {
        rows.add(
            obj(
                "isin",
                g.isin,
                "wkn",
                g.wkn,
                "name",
                text(g.name),
                "quantity",
                val(g.saldo),
                "quantity_type",
                g.saldo_type == GVRWPDepotList.Entry.SALDO_TYPE_STCK ? "units" : "nominal",
                "price",
                val(g.price),
                "currency",
                curr(g.price),
                "price_type",
                g.pricetype == GVRWPDepotList.Entry.Gattung.PRICE_TYPE_VALUE ? "money" : "percent",
                "price_time",
                stamp(g.timestamp_price),
                "statement_time",
                stamp(e.timestamp)));
      }
    if (result.rest != null && !result.rest.isBlank()) failures.add("unparsed_data");
    return rows;
  }

  static List<Object> transactions(GVRWPDepotUms result) {
    List<Object> rows = new ArrayList<>();
    for (var e : result.getEntries())
      for (var i : e.instruments)
        for (var t : i.transactions) {
          String kind = null;
          boolean units = t.anzahl != null && t.anzahl.getType() == TypedValue.TYPE_STCK;
          if (t.transaction_indicator
                  == GVRWPDepotUms.Entry.FinancialInstrument.Transaction
                      .INDICATOR_SETTLEMENT_CLEARING
              && !t.storno
              && units) {
            if (t.richtung == 2)
              kind = t.bezahlung == 1 ? "buy" : t.bezahlung == 2 ? "delivery_in" : null;
            if (t.richtung == 1)
              kind = t.bezahlung == 1 ? "sell" : t.bezahlung == 2 ? "delivery_out" : null;
          }
          // MT536's settlement amount includes costs; no invented execution price.
          // Unknown income/corporate actions remain visible, never auto-booked.
          rows.add(
              obj(
                  "isin",
                  i.isin,
                  "wkn",
                  i.wkn,
                  "name",
                  text(i.name),
                  "reference",
                  t.kundenreferenz,
                  "type",
                  kind,
                  "date",
                  day(t.datum),
                  "value_date",
                  day(t.datum_valuta),
                  "quantity",
                  val(t.anzahl),
                  "amount",
                  val(t.betrag),
                  "currency",
                  curr(t.betrag),
                  "reversal",
                  t.storno,
                  "text",
                  text(t.freitext_details),
                  "accrued_interest",
                  val(t.stueckzinsen),
                  "quantity_type",
                  units ? "units" : "nominal",
                  "indicator",
                  t.transaction_indicator));
        }
    if (result.rest != null && !result.rest.isBlank()) failures.add("unparsed_data");
    return rows;
  }

  static List<Object> cash(GVRKUms result) {
    List<Object> rows = new ArrayList<>();
    for (var t : result.getFlatData())
      rows.add(
          obj(
              "date",
              day(t.bdate),
              "value_date",
              day(t.valuta),
              "amount",
              val(t.value),
              "currency",
              curr(t.value),
              "reference",
              t.instref,
              "reversal",
              t.isStorno,
              "text",
              text(t.text),
              "usage",
              text(t.usage)));
    if (result.restMT940.length() > 0 || result.restMT942.length() > 0)
      failures.add("unparsed_data");
    return rows;
  }

  static Object fetch() throws Exception {
    TimeZone.setDefault(TimeZone.getTimeZone("Europe/Berlin"));
    if (!Set.of("accounts", "transactions", "holdings", "depot_transactions")
        .contains(request.get("operation"))) throw new IllegalArgumentException();
    Properties config = new Properties();
    config.setProperty("client.product.name", request.get("product_id"));
    config.setProperty("client.product.version", productVersion());
    config.setProperty("log.loglevel.default", "0");
    route();
    HBCIUtils.init(config, new Callback());
    try (Passport p = new Passport(Path.of(request.get("cache")));
        HBCIHandler h = new HBCIHandler("300", p)) {
      Konto[] accounts = p.getAccounts();
      List<Object> rows = new ArrayList<>();
      String op = request.get("operation");
      List<HBCIJob> jobs = new ArrayList<>();
      if (op.equals("accounts")) {
        return accounts(accounts, h.isSupported("SaldoReq"), k -> job(h, "SaldoReq", k), h::execute);
      } else {
        Konto selected =
            Arrays.stream(accounts)
                .filter(k -> accountId(k).equals(request.get("account_id")))
                .findFirst()
                .orElseThrow();
        String name =
            switch (op) {
              case "transactions" -> h.isSupported("KUmsAllCamt") ? "KUmsAllCamt" : "KUmsAll";
              case "holdings" -> "WPDepotList";
              case "depot_transactions" -> "WPDepotUms";
              default -> throw new IllegalArgumentException();
            };
        HBCIJob j = job(h, name, selected);
        if (!op.equals("holdings")) {
          if (request.containsKey("start"))
            j.setParam("startdate", java.sql.Date.valueOf(request.get("start")));
          if (request.containsKey("end"))
            j.setParam("enddate", java.sql.Date.valueOf(request.get("end")));
        }
        j.addToQueue();
        jobs.add(j);
      }
      if (!jobs.isEmpty()) {
        HBCIExecStatus status = h.execute();
        executionStatus(status);
        if (!status.isOK()) throw new IllegalStateException();
        for (HBCIJob j : jobs) {
          var r = j.getJobResult();
          returns(r.getGlobStatus());
          returns(r.getJobStatus());
          if (!r.isOK()) throw new IllegalStateException();
          if (r instanceof GVRWPDepotList x) rows = holdings(x);
          if (r instanceof GVRWPDepotUms x) rows = transactions(x);
          if (r instanceof GVRKUms x) rows = cash(x);
        }
      }
      return result(rows);
    } finally {
      HBCIUtils.done();
    }
  }

  public static void main(String[] args) {
    System.setOut(new PrintStream(OutputStream.nullOutputStream()));
    System.setErr(new PrintStream(OutputStream.nullOutputStream()));
    try {
      request = new HashMap<>();
      String line;
      while ((line = INPUT.readLine()) != null && !line.isEmpty()) {
        int sep = line.indexOf('=');
        request.put(
            line.substring(0, sep),
            new String(
                Base64.getDecoder().decode(line.substring(sep + 1)), StandardCharsets.UTF_8));
      }
      if (request.getOrDefault("product_id", "").isBlank()
          || request.getOrDefault("pin", "").isBlank()) throw new IllegalStateException();
      emit(fetch());
    } catch (Throwable e) {
      emit(failed(e));
    }
  }
}
