package com.shop.service

import java.math.BigDecimal

import org.springframework.stereotype.Service

import com.shop.model.Order

@Service
class OrderServiceImpl : OrderService {

    override fun computeRevenue(orders: List<Order>): BigDecimal {
        var total = BigDecimal.ZERO
        for (order in orders) {
            if (order.total > BigDecimal.ZERO) {
                total = total.add(order.total)
            }
        }
        return total
    }
}
