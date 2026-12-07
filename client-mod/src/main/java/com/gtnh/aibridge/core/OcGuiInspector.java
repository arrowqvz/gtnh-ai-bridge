package com.gtnh.aibridge.core;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import net.minecraft.entity.player.EntityPlayer;

/**
 * Reflection-only client inspector and input dispatcher for OpenComputers (GTNH 1.12.x) GUIs (1.4.0).
 *
 * <p>
 * Supports reading the client-side {@code li.cil.oc.api.internal.TextBuffer} of an open
 * {@code li.cil.oc.client.gui.Screen} (zero server dependency), inspecting {@code li.cil.oc.client.gui.Case} power
 * state, and injecting clipboard text / Enter / Ctrl+C / key events via OC's own client {@code TextBuffer} methods.
 * </p>
 */
public final class OcGuiInspector {

    /** Safety cap on columns read from a TextBuffer. */
    public static final int MAX_COLUMNS = 160;
    /** Safety cap on rows read from a TextBuffer. */
    public static final int MAX_ROWS = 50;
    /** LWJGL key code for Return/Enter. */
    public static final int KEY_RETURN = 28;
    /** LWJGL key code for Left Control. */
    public static final int KEY_LCONTROL = 29;
    /** LWJGL key code for C (used with Ctrl+C interrupt). */
    public static final int KEY_C = 46;

    private OcGuiInspector() {}

    /**
     * @param screen open screen object (may be {@code null})
     * @return {@code true} when {@code screen} is an OpenComputers GUI or exposes an OC {@code buffer()}
     */
    public static boolean isOcGui(Object screen) {
        if (screen == null) {
            return false;
        }
        String name = screen.getClass().getName().toLowerCase(Locale.ROOT);
        if (name.startsWith("li.cil.oc.client.gui.")) {
            return true;
        }
        return invokeNoArg(screen, "buffer") != null && hasMethod(screen, "bufferColumns");
    }

    /**
     * Extracts OpenComputers screen text lines or computer case status from an open GUI.
     *
     * @param screen currently open {@code GuiScreen}
     * @return structured OC metadata JSON or {@code null} when not an OC screen
     */
    public static JsonObject inspect(Object screen) {
        if (!isOcGui(screen)) {
            return null;
        }
        JsonObject oc = BridgeJson.object();
        String clsName = screen.getClass().getName();
        oc.addProperty("guiKind", ItemNbtInspector.classifyGuiStation(clsName));
        oc.addProperty("guiClass", clsName);

        Object buffer = resolveBuffer(screen);
        if (buffer != null) {
            oc.addProperty("hasBuffer", true);
            int width = readIntMethod(buffer, "getViewportWidth", readIntMethod(buffer, "getWidth",
                    readIntMethod(screen, "bufferColumns", 0)));
            int height = readIntMethod(buffer, "getViewportHeight", readIntMethod(buffer, "getHeight",
                    readIntMethod(screen, "bufferRows", 0)));
            width = Math.max(0, Math.min(MAX_COLUMNS, width));
            height = Math.max(0, Math.min(MAX_ROWS, height));
            oc.addProperty("width", width);
            oc.addProperty("height", height);

            Object hasKeyboard = invokeNoArg(screen, "hasKeyboard");
            if (hasKeyboard instanceof Boolean) {
                oc.addProperty("hasKeyboard", ((Boolean) hasKeyboard).booleanValue());
            }
            Object powerState = invokeNoArg(buffer, "getPowerState");
            if (powerState instanceof Boolean) {
                oc.addProperty("powerState", ((Boolean) powerState).booleanValue());
            }

            List<String> lines = readBufferLines(buffer, width, height);
            JsonArray linesArr = BridgeJson.array();
            StringBuilder joined = new StringBuilder();
            for (int i = 0; i < lines.size(); i++) {
                String line = lines.get(i);
                linesArr.add(BridgeJson.primitive(line));
                if (i > 0) {
                    joined.append('\n');
                }
                joined.append(line);
            }
            oc.addProperty("lineCount", lines.size());
            oc.add("lines", linesArr);
            oc.addProperty("text", joined.toString());
        } else {
            oc.addProperty("hasBuffer", false);
        }

        // Case / Robot / Server GUI inspection
        Object computer = invokeNoArg(screen, "computer");
        if (computer == null) {
            computer = readField(screen, "computer");
        }
        if (computer != null) {
            JsonObject comp = BridgeJson.object();
            Object running = invokeNoArg(computer, "isRunning");
            if (running == null) {
                running = invokeNoArg(computer, "li$cil$oc$common$tileentity$traits$Computer$$_isRunning");
            }
            if (running instanceof Boolean) {
                comp.addProperty("isRunning", ((Boolean) running).booleanValue());
            }
            Object errored = invokeNoArg(computer, "hasErrored");
            if (errored instanceof Boolean) {
                comp.addProperty("hasErrored", ((Boolean) errored).booleanValue());
            }
            oc.add("computer", comp);
        }
        Object powerBtn = invokeNoArg(screen, "powerButton");
        if (powerBtn == null) {
            powerBtn = readField(screen, "powerButton");
        }
        if (powerBtn != null) {
            Object x = readField(powerBtn, "xPosition");
            if (x == null) {
                x = readField(powerBtn, "field_146128_h");
            }
            Object y = readField(powerBtn, "yPosition");
            if (y == null) {
                y = readField(powerBtn, "field_146129_i");
            }
            Object w = readField(powerBtn, "width");
            if (w == null) {
                w = readField(powerBtn, "field_146120_f");
            }
            Object h = readField(powerBtn, "height");
            if (h == null) {
                h = readField(powerBtn, "field_146121_g");
            }
            if (x instanceof Number && y instanceof Number) {
                JsonObject btn = BridgeJson.object();
                int bx = ((Number) x).intValue();
                int by = ((Number) y).intValue();
                int bw = w instanceof Number ? ((Number) w).intValue() : 18;
                int bh = h instanceof Number ? ((Number) h).intValue() : 18;
                btn.addProperty("x", bx + bw / 2);
                btn.addProperty("y", by + bh / 2);
                btn.addProperty("width", bw);
                btn.addProperty("height", bh);
                oc.add("powerButton", btn);
            }
        }
        return oc;
    }

    /**
     * Dispatches text / Enter / Ctrl+C / key input directly into an OpenComputers {@code TextBuffer}.
     *
     * @param screen open OC screen
     * @param player client player (may be {@code null} in headless unit tests)
     * @param text optional text string to paste via {@code clipboard}
     * @param enter whether to send Return/Enter after pasting
     * @param ctrlC whether to send Ctrl+C interrupt before text
     * @param keyCode optional extra LWJGL key code to press and release
     * @return {@code true} if dispatched through an OC {@code TextBuffer}, {@code false} if no OC buffer was present
     */
    public static boolean dispatchToTextBuffer(
            Object screen,
            EntityPlayer player,
            String text,
            boolean enter,
            boolean ctrlC,
            Integer keyCode) {
        Object buffer = resolveBuffer(screen);
        if (buffer == null) {
            return false;
        }
        if (ctrlC) {
            invokeKey(buffer, "keyDown", '\0', KEY_LCONTROL, player);
            invokeKey(buffer, "keyDown", (char) 3, KEY_C, player);
            invokeKey(buffer, "keyUp", (char) 3, KEY_C, player);
            invokeKey(buffer, "keyUp", '\0', KEY_LCONTROL, player);
        }
        if (text != null && !text.isEmpty()) {
            boolean pasted = invokeClipboard(buffer, text, player);
            if (!pasted) {
                for (int i = 0; i < text.length(); i++) {
                    char ch = text.charAt(i);
                    invokeKey(buffer, "keyDown", ch, 0, player);
                    invokeKey(buffer, "keyUp", ch, 0, player);
                }
            }
        }
        if (enter) {
            invokeKey(buffer, "keyDown", '\r', KEY_RETURN, player);
            invokeKey(buffer, "keyUp", '\r', KEY_RETURN, player);
        }
        if (keyCode != null) {
            char ch = keyCode.intValue() == KEY_RETURN ? '\r' : '\0';
            invokeKey(buffer, "keyDown", ch, keyCode.intValue(), player);
            invokeKey(buffer, "keyUp", ch, keyCode.intValue(), player);
        }
        return true;
    }

    private static List<String> readBufferLines(Object buffer, int width, int height) {
        List<String> rawLines = new ArrayList<String>(height);
        Method getChar = findMethod(buffer.getClass(), "get", int.class, int.class);
        Method getCodePoint = findMethod(buffer.getClass(), "getCodePoint", int.class, int.class);
        if (getChar == null && getCodePoint == null) {
            return rawLines;
        }
        int lastNonEmpty = -1;
        for (int row = 0; row < height; row++) {
            StringBuilder line = new StringBuilder(width);
            for (int col = 0; col < width; col++) {
                try {
                    if (getCodePoint != null) {
                        Object cp = getCodePoint.invoke(buffer, Integer.valueOf(col), Integer.valueOf(row));
                        if (cp instanceof Number) {
                            int codePoint = ((Number) cp).intValue();
                            if (codePoint >= 0x20 && Character.isValidCodePoint(codePoint)) {
                                line.appendCodePoint(codePoint);
                            } else {
                                line.append(' ');
                            }
                            continue;
                        }
                    }
                    if (getChar != null) {
                        Object chObj = getChar.invoke(buffer, Integer.valueOf(col), Integer.valueOf(row));
                        char ch = chObj instanceof Character ? ((Character) chObj).charValue() : ' ';
                        line.append(ch >= 0x20 ? ch : ' ');
                    }
                } catch (Throwable ignored) {
                    line.append(' ');
                }
            }
            String trimmedRight = rtrim(line.toString());
            if (!trimmedRight.isEmpty()) {
                lastNonEmpty = row;
            }
            rawLines.add(trimmedRight);
        }
        if (lastNonEmpty < 0) {
            return new ArrayList<String>();
        }
        return rawLines.subList(0, lastNonEmpty + 1);
    }

    private static String rtrim(String s) {
        int end = s.length();
        while (end > 0 && s.charAt(end - 1) <= ' ') {
            end--;
        }
        return s.substring(0, end);
    }

    private static Object resolveBuffer(Object screen) {
        if (screen == null) {
            return null;
        }
        Object buf = invokeNoArg(screen, "buffer");
        if (buf == null) {
            buf = readField(screen, "buffer");
        }
        return buf;
    }

    private static boolean invokeClipboard(Object buffer, String text, EntityPlayer player) {
        Method m = findCompatibleMethod(buffer.getClass(), "clipboard", String.class, EntityPlayer.class);
        if (m == null) {
            return false;
        }
        try {
            m.invoke(buffer, text, player);
            return true;
        } catch (Throwable ignored) {
            return false;
        }
    }

    private static void invokeKey(Object buffer, String methodName, char ch, int keyCode, EntityPlayer player) {
        Method m = findCompatibleMethod(buffer.getClass(), methodName, char.class, int.class, EntityPlayer.class);
        if (m == null) {
            return;
        }
        try {
            m.invoke(buffer, Character.valueOf(ch), Integer.valueOf(keyCode), player);
        } catch (Throwable ignored) {
            // ignore
        }
    }

    private static int readIntMethod(Object obj, String name, int fallback) {
        Object val = invokeNoArg(obj, name);
        return val instanceof Number ? ((Number) val).intValue() : fallback;
    }

    private static boolean hasMethod(Object obj, String name) {
        return findMethod(obj.getClass(), name) != null;
    }

    private static Method findMethod(Class<?> cls, String name, Class<?>... params) {
        try {
            Method m = cls.getMethod(name, params);
            m.setAccessible(true);
            return m;
        } catch (Throwable ignored) {
            // fall through
        }
        Class<?> current = cls;
        while (current != null && current != Object.class) {
            try {
                Method m = current.getDeclaredMethod(name, params);
                m.setAccessible(true);
                return m;
            } catch (NoSuchMethodException ignored) {
                current = current.getSuperclass();
            } catch (Throwable ignored) {
                return null;
            }
        }
        return null;
    }

    private static Method findCompatibleMethod(Class<?> cls, String name, Class<?>... params) {
        Method exact = findMethod(cls, name, params);
        if (exact != null) {
            return exact;
        }
        for (Method m : cls.getMethods()) {
            if (!m.getName().equals(name)) {
                continue;
            }
            Class<?>[] pt = m.getParameterTypes();
            if (pt.length != params.length) {
                continue;
            }
            boolean ok = true;
            for (int i = 0; i < pt.length; i++) {
                if (pt[i] == params[i]) {
                    continue;
                }
                if (!pt[i].isPrimitive() && !params[i].isPrimitive() && pt[i].isAssignableFrom(params[i])) {
                    continue;
                }
                if (pt[i] == Object.class && !params[i].isPrimitive()) {
                    continue;
                }
                ok = false;
                break;
            }
            if (ok) {
                m.setAccessible(true);
                return m;
            }
        }
        return null;
    }

    private static Object invokeNoArg(Object obj, String name) {
        Method m = findMethod(obj.getClass(), name);
        if (m == null) {
            return null;
        }
        try {
            return m.invoke(obj);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static Object readField(Object obj, String name) {
        Class<?> current = obj.getClass();
        while (current != null && current != Object.class) {
            try {
                Field f = current.getDeclaredField(name);
                f.setAccessible(true);
                return f.get(obj);
            } catch (NoSuchFieldException ignored) {
                current = current.getSuperclass();
            } catch (Throwable ignored) {
                return null;
            }
        }
        return null;
    }
}
