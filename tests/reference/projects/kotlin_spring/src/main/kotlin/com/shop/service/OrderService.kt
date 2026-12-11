package com.shop.service

import java.math.BigDecimal

import com.shop.model.Order

interface OrderService {
    fun computeRevenue(orders: List<Order>): BigDecimal
}
