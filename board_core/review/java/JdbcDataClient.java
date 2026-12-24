import java.io.*;
import java.nio.charset.StandardCharsets;
import java.sql.*;
import java.util.Base64;

/** One JDBC operation per process. Connection details and parameters arrive on stdin only. */
public final class JdbcDataClient {
    private static String decode(String value) {
        return new String(Base64.getDecoder().decode(value), StandardCharsets.UTF_8);
    }

    private static String encode(String value) {
        return Base64.getEncoder().encodeToString(value.getBytes(StandardCharsets.UTF_8));
    }

    private static String readLine(BufferedReader reader) throws IOException {
        String line = reader.readLine();
        if (line == null) throw new IOException("truncated request");
        return line;
    }

    private static String jsonString(String value) {
        return "\"" + encode(value) + "\"";
    }

    public static void main(String[] args) {
        int kind = 0;
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
            String url = decode(readLine(reader));
            String user = decode(readLine(reader));
            String password = decode(readLine(reader));
            String sql = decode(readLine(reader));
            int timeout = Integer.parseInt(readLine(reader));
            int count = Integer.parseInt(readLine(reader));
            DriverManager.setLoginTimeout(timeout);
            try (Connection connection = DriverManager.getConnection(url, user, password)) {
                connection.setAutoCommit(false);
                try (PreparedStatement statement = connection.prepareStatement(sql)) {
                    statement.setQueryTimeout(timeout);
                    for (int i = 0; i < count; i++) {
                        String[] parts = readLine(reader).split("\\t", -1);
                        String type = parts[0];
                        String value = decode(parts[1]);
                        if ("n".equals(type)) statement.setNull(i + 1, Types.VARCHAR);
                        else if ("s".equals(type)) statement.setString(i + 1, value);
                        else if ("b".equals(type)) statement.setBoolean(i + 1, Boolean.parseBoolean(value));
                        else if ("i".equals(type)) statement.setLong(i + 1, Long.parseLong(value));
                        else if ("d".equals(type)) statement.setBigDecimal(i + 1, new java.math.BigDecimal(value));
                        else throw new IOException("unsupported parameter type");
                    }
                    boolean query = statement.execute();
                    connection.commit();
                    if (!query) {
                        kind = 1;
                        System.out.println("{\"count\":" + statement.getUpdateCount() + "}");
                        return;
                    }
                    kind = 2;
                    try (ResultSet rows = statement.getResultSet()) {
                        ResultSetMetaData meta = rows.getMetaData();
                        StringBuilder out = new StringBuilder("{\"rows\":[");
                        boolean firstRow = true;
                        while (rows.next()) {
                            if (!firstRow) out.append(',');
                            firstRow = false;
                            out.append('[');
                            for (int i = 1; i <= meta.getColumnCount(); i++) {
                                if (i > 1) out.append(',');
                                Object value = rows.getObject(i);
                                if (value == null) out.append("{\"t\":\"n\"}");
                                else if (value instanceof Boolean || value instanceof Number)
                                    out.append("{\"t\":\"j\",\"v\":\"").append(encode(value.toString())).append("\"}");
                                else if (value instanceof byte[])
                                    out.append("{\"t\":\"s\",\"v\":\"").append(encode(Base64.getEncoder().encodeToString((byte[]) value))).append("\"}");
                                else out.append("{\"t\":\"s\",\"v\":\"").append(encode(value.toString())).append("\"}");
                            }
                            out.append(']');
                        }
                        out.append("]}");
                        System.out.println(out.toString());
                    }
                } catch (SQLException error) {
                    try { connection.rollback(); } catch (SQLException ignored) { }
                    throw error;
                }
            }
        } catch (SQLException error) {
            System.out.println("{\"error\":\"sql\"}");
        } catch (IOException | RuntimeException error) {
            System.out.println("{\"error\":\"protocol\"}");
        }
    }
}
