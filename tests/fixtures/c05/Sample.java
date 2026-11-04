package com.example;

import java.util.List;
import java.util.ArrayList;

public class Sample {
    private final String dsn;
    public static final String VERSION = "1.0";

    public Sample(String dsn) {
        this.dsn = dsn;
    }

    public String findUser(int userId) {
        if (userId <= 0) {
            return null;
        }
        return "user-" + userId;
    }

    public static class Cache {
        private int hits;

        public void record() {
            hits += 1;
        }
    }

    public interface Loader {
        String load(String key);
    }

    public List<String> all() {
        return new ArrayList<>();
    }
}
