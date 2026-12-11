package com.shop.repository

import org.springframework.data.jpa.repository.JpaRepository

import com.shop.model.Order

interface OrderRepository : JpaRepository<Order, Long> {
    fun findByTotalGreaterThan(threshold: java.math.BigDecimal): List<Order>
}
