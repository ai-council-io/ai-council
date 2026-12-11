package com.shop.service;

import java.math.BigDecimal;
import java.util.List;

import com.shop.model.Order;

public interface OrderService {
    BigDecimal computeRevenue(List<Order> orders);
}
