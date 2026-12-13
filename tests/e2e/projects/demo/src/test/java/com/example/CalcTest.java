package com.example;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;

class CalcTest {
    @Test
    void addsSmallNumbers() {
        assertEquals(4, new Calc().add(2, 2));
    }

    @Test
    void addsWrong() {
        assertEquals(5, new Calc().add(2, 2), "two plus two");
    }
}
