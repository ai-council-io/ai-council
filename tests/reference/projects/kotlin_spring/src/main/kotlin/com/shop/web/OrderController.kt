package com.shop.web

import java.math.BigDecimal

import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.RestController

import com.shop.model.Order
import com.shop.service.OrderService

@RestController
class OrderController(private val orderService: OrderService) {

    @GetMapping("/revenue")
    fun revenue(orders: List<Order>): BigDecimal {
        return orderService.computeRevenue(orders)
    }
}
